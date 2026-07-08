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
(for any other CAD) or an **IFC4** file — see "Exports (DXF / IFC / macro)" below.

X-ray algorithm: voxel accumulation (count occupied depth layers per pixel
column, not raw point count) + sqrt tone mapping. Matches PointCab output.

## Environment

- **Python**: 3.14 in `.venv/`
- **Activate**: `source .venv/bin/activate`
- **Run CLI**: `.venv/bin/python -m cloud2section` (the `.venv/bin/*` console
  scripts have stale shebangs from before the repo folder was moved — always go
  through `.venv/bin/python -m …`)
- **Install/update**: `.venv/bin/python -m pip install -e .`
- **Run tests**: `.venv/bin/python -m pytest tests/`
- **Platform**: Fedora Linux

## Repository layout

```
cloud2section/          ← repo root (also used as a project here for testing)
├── README.md
├── CLAUDE.md
├── cloud2section/      ← Python package
│   ├── cli.py           entry point: cloud loading, section dispatch, probe/init/run/info/export
│   ├── geometry.py      vertical plane from 2 XY picks, projection math
│   ├── projection.py    vectorised voxel X-ray + surface render (numpy only)
│   ├── project.py       TOML loader + dataclasses (Project, SectionDef, PlanDef)
│   ├── layout.py        sections.json → flat-layout primitives shared by every exporter
│   ├── freecad_macro.py .FCMacro emitter (consumes layout.py's Layout; optional TechDraw print pages)
│   ├── dxf_export.py    DXF emitter (ezdxf; combined sheet + per-element split)
│   ├── ifc_export.py    IFC4 emitter (ifcopenshell; storey per element)
│   ├── gui.py           PyQt6 main window, TOML I/O, cloud loader thread
│   └── canvas.py        QGraphicsView canvases + interactive items
├── tests/              ← pytest suite (geometry/projection/project/CLI helpers/GUI TOML I/O/
│   │                     layout goldens/DXF readback/exports/GUI export+queue)
│   └── data/           ← layout fixtures + golden .FCMacro files (see test_layout.py)
├── example/
│   └── example_project.toml
├── Templates/           ← ScanArc A3-landscape TechDraw template (see "Print pages" below)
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
| `ezdxf` | DXF export (IMAGE/IMAGEDEF entities) |
| `ifcopenshell` | IFC4 export (Site/Building/Storey hierarchy + textured quads) |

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
cloud2section run   project.toml           # sequential by default (1 image at a time)
cloud2section run   project.toml --jobs 0  # opt-in parallel: auto, capped at 4 (more RAM)
cloud2section run   project.toml --no-macro  # skip the .FCMacro (GUI background queue)
cloud2section probe project.toml <name>    # diagnose slab placement
cloud2section info  project.toml           # print summary
cloud2section export dxf     project.toml  # DXF sheet + per-element DXFs (--no-split for sheet only)
cloud2section export ifc     project.toml  # IFC4 (Site > Building > Storey per element)
cloud2section export macro   project.toml  # regenerate .FCMacro only (no rendering)
```

## Project TOML schema

```toml
[project]
name           = "My House"
output_dir     = "sections"
cell_size      = 0.005
slab_depth     = 0.30
n_voxel_layers = 64

# Optional: TechDraw print page per element (see "Print pages" below).
# Omitting page_template entirely skips page generation (default); an
# element also needs its own include_layout = true (below) to get a page.
# page_template   = "template.svg"
# project_code    = "MYH"  # 3-letter code; short Building BIM object label
# project_street  = "Bahnhofstrasse 1"
# project_town    = "8000 Zürich"
# owner_name      = "Jane Doe"
# owner_address1  = "Seestrasse 2"
# owner_address2  = "8001 Zürich"
# scale           = "1:100"  # one of SCALE_OPTIONS ("1:100", "1:50")

# One or more aligned clouds. Every render uses ALL clouds merged unless it names
# a subset with `clouds = [...]`. Legacy single `las_file = "cloud/scan.e57"` under
# [project] is still accepted and becomes one cloud named after its filename
# (including extension, e.g. "scan.e57").
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"

[[clouds]]
name = "photo"
path = "cloud/photogrammetry.e57"

[[facades]]
name   = "nord"
points = [[x1, y1], [x2, y2]]      # XY only; pick left-to-right facing facade
# w_front = 1.0   # metres in front of plane toward camera (default: 1.0)
# w_back  = 20.0  # metres behind plane into building (default: all / ∞)
# cell_size / n_voxel_layers / render_mode / point_size override project defaults
# clouds = ["lidar"]   # optional: render this facade from a subset of clouds
# include_layout = true   # optional: give this facade a numbered TechDraw print page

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
```

### Multiple clouds

`[[clouds]]` entries (each `name` + `path`, paths relative to the TOML) load
aligned point clouds — alignment is the user's job (e.g. CloudCompare), the app
never transforms them. Per facade/section/plan, `clouds = ["a", "b"]` restricts
the render to that subset; **omitting the key renders from all clouds merged**
(the default). Disabling a cloud is the supported fix for a sparse photogrammetry
roof sitting above a dense LiDAR ceiling: the roof plan sets `clouds = ["photo"]`
so `_auto_cell_size` (surface mode) sees only the sparse cloud and coarsens the
pixel to a solid surface instead of seeing through to the dense floor below.

Implementation: `project.CloudDef` + `SectionDef.clouds`/`PlanDef.clouds`;
`load_project` parses `[[clouds]]` (or synthesizes one from legacy `las_file`),
enforces unique names and valid references. The CLI loads all clouds **once** via
`cli._load_all_clouds` into a single concatenated `points`/`colors` array plus a
per-point `source` tag (uint8 cloud id); `cli._select_subset` returns the full
arrays uncopied when `clouds is None`, else masks by `source` — so the all-clouds
default keeps v0.5.0's single-resident-set memory profile and only a disabled-cloud
render pays a (small) subset copy. The GUI shows a **Clouds** panel (add/remove)
and a per-section **Render from** checkbox group (`_CloudCheckRow`); all checked =
None = all.

**Auto-derived cloud names use the filename including extension** (e.g.
`scan.laz`), not the stem. This applies everywhere a name is generated from a
file: GUI add (`_open_cloud_file` → `_unique_item_name("clouds", las_path.name)`), GUI and
`project.py` legacy `las_file` synthesis, and the CLI `init` template. The cloud
`name` is the identifier used by the panel label, the **Render from** checkboxes
and the per-section `clouds = [...]` references, so they all stay consistent.
Explicit `[[clouds]]` names a user chose are preserved verbatim.

### Facade slab model

The section **plane** is placed at the wall surface (at the picks). **Facades
are fixed and non-configurable (v0.18.0)**: always the section-line plane
(`w=0`) to full depth behind it (`w=-∞`), unconditionally —

```
facade plane  →  [full depth behind, unbounded]  →  ...
```

`w_front`/`w_back`/`slab_depth` on a `[[facades]]` entry are accepted (kept
for schema/round-trip compatibility, e.g. a hand-edited or older-version
TOML) but **completely inert** — `cli._vertical_bounds`' facade branch reads
none of them. This replaced the old asymmetric model (`w_front` default 1 m
camera-side cap, `w_back` default ∞) — simplified because the whole point of
the old front cap (keeping scanner noise/near-wall clutter out of the frame)
turned out not to matter in practice, and removing the configurability
removed a source of legacy `w_front`/`w_back`/`slab_depth` terminology
confusion for no real loss of capability (surface mode's other levers —
`cell_size`, `point_size`/`cloud_point_sizes` — are what actually matter for
image quality; see "render_mode and point_size" below).

For **cut sections**, the slab model is **unchanged**: it sits on the
opposite side from where a facade's old front cap sat — in the direction of
the cut (the GUI's direction triangle points this way):

```
[w_back depth]  →  cut plane  →  [w_front slab]  →  (the direction you're looking)
 0.0 m (default)                    2.0 m (default)
```

Set `w_back` (or legacy `slab_depth`) to also render some depth behind the
viewer, on the camera side of the cut. Sections still fully honour
`w_front`/`w_back`/`slab_depth` — only facades became inert to these fields.

#### Facade vs section: which side is `w_front`?

`cli._vertical_bounds` returns `(w_min, w_max)` in the plane's `w` (normal)
coordinate, where **positive `w` is always the camera/scanner side** (outward
from the wall) — this part never changes and is asserted by
`geometry.define_vertical_plane` / `test_geometry.py`.

- **Facades**: fixed (v0.18.0) — always `(w_min, w_max) = (-_INF_DEPTH, 0.0)`,
  no `w_front`/`w_back` concept for rendering at all (see "Facade slab model"
  above).
- **Sections**: `w_front` → `-w` (the direction of the cut), `w_back` → `+w`
  (behind the viewer, camera side) — unchanged.

Why the split: the GUI's direction triangle (`canvas.py`, `FacadeItem._uvn`)
points at `-w` for both types — "into the cut/view direction", not outward —
so the props-panel labels **"Depth in front"/"Depth behind"** need to describe
`-w`/`+w` consistently with what the triangle shows for whichever field the
user is actually shown (facades don't expose these fields at all — they
always render with the fixed default slab, so there's no label to get wrong
there). Since sections default to `w_front` holding nearly all the meaningful
content (2 m) and `w_back` holding none (0 m), "Depth in front" had to end up
on the triangle's side (`-w`) for the default 2 m slab to actually match what
the triangle points at — hence the swap. `canvas.py`'s `_corners_scene`,
`_move_front`/`_move_back`, and the front/back handle placement in `_rebuild`
mirror this (section-only; facades have no rectangle/handles), so the drawn
slab always matches what `cli._vertical_bounds` renders — same invariant as
the direction-triangle fix, just for the section rectangle instead of the
line-only facade case.

**If you ever touch `_vertical_bounds` or the section branch of
`_corners_scene`/`_move_front`/`_move_back` again, change them together** —
this is the second time a facade/section sign convention has needed fixing in
this codebase (see the direction-triangle history above), and the two are
independent enough that it's easy to update one and forget the other.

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

`point_size` (default `1`, TOML-only — see below) sets the square (or disk, see
`_CIRCLE_THRESHOLD`) footprint in pixels per point for surface mode. **There is
no interior hole-fill (removed v0.18.0)** — a coverage gap not reached by any
point's grown footprint now renders as a visible white pinhole; `cell_size`
(coarser grid) and `point_size`/`cloud_point_sizes` (bigger footprint) are the
two manual levers to compensate. **The footprint growth itself IS depth-aware**
(`_dilate_points`; briefly made order-based/non-depth-aware in v0.18.0, which
caused a real regression — facades reading as see-through into interior
rooms — and was reverted in v0.18.2, see "Why surface-mode facades render
slower" below): a target pixel is grown into only when the growing point is
nearer the camera than whatever already occupies it, so within reach of
`point_size`, the correct (nearer) side of a wall always wins a shared gap
pixel over whatever's behind it — this is the same property that makes
CloudCompare's own "increase point size until solid" trick work (GPU
depth-tested point sprites). Because surface mode also **auto-sizes the
pixel** to the point density (see `auto_cell` / `_auto_cell_size`), a sparse
photogrammetry roof still renders more solidly at a coarser resolution *when
rendered alone*, independent of point_size.

#### Point size: 2px default, manual per-cloud override (v0.13.5; default raised in v0.16.0)

Every point renders at one **uniform default pixel footprint** — `point_size`
(project/section/plan scalar) defaults to `1`, which is a **sentinel**, not the
actual rendered size: it means "use `_DEFAULT_SURFACE_POINT_SIZE`"
(`projection.py`, `= 2` since v0.16.0, was `1`/true native single-pixel
before) unless a specific cloud has its own `cloud_point_sizes` entry. This
applies uniformly regardless of which or how many source clouds are present.
There is deliberately no automatic *per-cloud* sizing: an earlier version
(v0.12.1–v0.13.4) auto-derived a *different* splat size for each source cloud
by comparing that cloud's own ideal `_auto_cell_size` to the shared grid's,
specifically to make a sparse photogrammetry cloud read as solid when merged
with a denser lidar cloud. That was removed — it made *why* one cloud's points
were bigger than another's opaque and unpredictable, and for genuinely large
density mismatches it still couldn't guarantee solidity anyway (see git
history for the full back-and-forth, including a v0.12.1 floor-of-2 that was
tried and reverted, and a numeric cap that was tried and reverted). Whether a
specific cloud needs a bigger footprint than the default in a given facade is
now entirely a manual, visible decision (below), not a heuristic guess.

**The default footprint was raised from 1px (true native) to 2px in
v0.16.0** — `_DEFAULT_SURFACE_POINT_SIZE` in `projection.py`, consulted at two
spots inside `generate_surface`: the `point_size_overrides.get(cid,
_DEFAULT_SURFACE_POINT_SIZE)` fallback for an unmentioned cloud, and the
"no overrides at all" fast path, which also calls `_dilate_points` (was
`_depth_aware_splat` before v0.18.0; it used to skip the step entirely at
true 1px native, since native needed no growth). Reasoning: true native size
read as faintly see-through too often in practice, and 2px is a small enough
footprint to read as solid by default without an obviously blocky look. This
only moves the **sentinel's** target value; the sentinel mechanism itself
(`1` = "use the default, consult the per-cloud table"; anything else =
"explicit legacy uniform override, bypass the per-cloud table entirely") is
unchanged, so `cloud_point_sizes` overrides keep working exactly as before.

**Interior hole-fill was removed in v0.18.0; depth-aware point growth was
briefly removed too, then restored in v0.18.2 after a real regression** —
surface mode was too slow on real projects (confirmed empirically: the same
facade on a real 222M-point project went from 57s at 5mm/px cell_size to
7m12s at 2mm/px, worse than the pixel-count ratio alone predicts, because
CPU utilization collapsed under memory pressure from the flood-fill/splat
buffers). The morphological closing + border-flood-fill pinhole filler
(`_fill_interior_holes`, `_close_radius_px`, `_CLOSE_RADIUS_MM`,
`_dilate_bool`/`_erode_bool`) is gone entirely, with no replacement — see
"Why surface-mode facades render slower" below for the full history. A
coverage gap not reached by any point's grown footprint stays a visible
pinhole; `cell_size` and `point_size`/`cloud_point_sizes` are the
compensating manual levers (both already user-controllable).

`_depth_aware_splat` (the point-growth step) was *also* simplified to a
non-depth-aware "last write wins" operation in the same v0.18.0 change, on
the reasoning that it was an acceptable simplification once hole-fill was
gone too. **That was wrong and was reverted in v0.18.2**: a facade's
exterior commonly has coverage gaps while the building's interior is
usually scanned more completely, and without a depth check, growing points
near a gap let whichever point's growth ran last in the loop win — usually
the (denser) interior — regardless of which side of the wall it was
actually on. Reported symptom: a facade rendering as see-through straight
through to interior rooms even at `point_size=6`, since growing the
footprint uniformly grows the wrong colour just as readily as the right
one. Renamed to `_dilate_points` but restored to full depth-aware behaviour
(a target pixel is grown into only when the growing point is nearer the
camera, `_CIRCLE_THRESHOLD` disk-vs-square switch included) — this is also
why CloudCompare's own "increase point size until solid" trick works: its
point-sprite rendering is GPU depth-tested, so an enlarged near point still
correctly occludes a far one at the same screen pixel. This property is
load-bearing for surface mode's basic usability, not a nice-to-have.

**An explicit non-default `point_size` (anything other than `1`) is a
deliberate legacy/manual override and always wins uniformly**, bypassing the
per-cloud override table below entirely — this is what keeps existing
projects with a hand-tuned `point_size` (e.g. `2`) rendering exactly as
before. `point_size` has **no GUI control** any more (removed from both
`FacadePropsWidget` and `PlanPropsWidget` — native size is always at least as
sharp, so there's nothing to tune from the GUI this way); it's still a valid
TOML key for anyone hand-editing the project file, and `get_state()` always
clears it to `None` on save (same migration pattern as the already-removed
`cell_size`/`n_voxel_layers` fields), so a facade/section only keeps a
non-default `point_size` until the next time its props form is touched.

```toml
[project]
render_mode = "xray"   # project default

[[facades]]
name        = "sud_roof"
render_mode = "surface"   # override for this facade
# point_size not set: every cloud renders at native size by default
```

#### Per-cloud manual point-size override

A specific facade can still be genuinely too sparse for one of its clouds
(e.g. a LiDAR scan that's thinner than usual over that particular wall) —
reading as faintly see-through at native size, and no longer automatically
closed by hole-fill (removed v0.18.0). Rather than the blunt, bypass-everything
`point_size` scalar above, `[[facades]]`/`[[sections]]`/`[[plans]]` can carry
`cloud_point_sizes = { cloud_name = pixels, ... }`: a per-cloud manual nudge
that substitutes just that cloud's footprint size, leaving every other
(unmentioned) cloud at native size.

```toml
[[facades]]
name = "west_wall"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = { lidar = 3 }   # nudge just this cloud; "photo" stays native
```

**GUI (reworked v0.13.6)**: the "Render from" group (`_CloudRenderRow` in
`gui.py`) shows one row per cloud with the render-from checkbox and a **plain**
point-size spin box — no grey ghost placeholder, no `"auto"` text, no clear
button. That whole hint pipeline (`MainWindow._auto_point_size_hints`, the
`load(…, auto_hints)` parameter, the post-render props reloads that refreshed
the hints) was removed: with per-cloud auto-derivation gone, the "auto" wording
was inaccurate and the ghost value could only ever say `1 px`. The spin simply
defaults to `1 px` (= native size) and the user raises it when a cloud renders
too sparse; `get_point_sizes()` stores only values above 1 into
`cloud_point_sizes` (an explicit `1` in a hand-edited TOML is dropped on the
next save of that element — same effective render). Because point size is a
surface-render concept (the splat footprint), **the size column is hidden while
the element's render mode is xray** (`_CloudRenderRow.set_sizes_visible`,
driven by the render combo's `currentTextChanged` in both props widgets, and
re-applied across `set_clouds` rebuilds). The checkbox is hidden at ≤1 cloud
(no render-from choice to make), and the whole group hides when neither column
has anything to show (xray + single cloud, or no clouds at all). Unchecking a
cloud disables (greys) its point-size field without clearing a stored value.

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

Macro embeds absolute image paths (resolved at generation time). Moving the
project folder requires re-running `cloud2section run` to regenerate the macro.
(Relative-path + `__file__` approach was abandoned: FreeCAD Flatpak resolves
`__file__` to its sandbox Macro dir, not the actual project folder.)

## FreeCAD macro — what it generates

All images are imported **flat on the XY plane at Z = -10 cm** (Z = -100 mm).
The macro finishes by calling `viewTop()` + ViewFit so FreeCAD opens in top view.

**Layout in the flat plane — three bands (top view, bottom → top in Y):**
1. **Plans** (Band 1): placed at their real-world XY centre, so the cloud origin
   `(0,0)` maps to FreeCAD `(0,0)`. Multiple floors stacked (toggle visibility).
   Each plan carries its two corner datums.
2. **Section datums + section lines** (Band 2): for each facade/section, its two
   datum crosses plus its **section line** (the P1→P2 pick laid horizontal). All
   section lines sit on one shared centreline (= the section-plane / Z-irrelevant
   reference); datum crosses spread diagonally around it. Columns are spaced by
   the **full datum-cross extent** so adjacent crosses never overlap.
3. **Section images + Z0 Level line** (Band 3): for each facade/section, the
   rendered image, sitting directly above its Band-2 column (same X anchor
   `fp1_x` = where P1/u=0 lands). Floor (Z=0) at the bottom, ceiling at the top;
   the same Y = the same real-world elevation across every image. A single
   **black** `Z0 Level` line marks Z=0 across the whole image row.

The two inter-band gaps each use `_GAP_PLAN_MM`. Images are decoupled from their
datums (datums in Band 2, image in Band 3) so the section line never overlaps an
image; they stay in one vertical column so it's clear which image owns which
datum set.

**BIM (Arch) hierarchy (v0.8.0).** The macro no longer uses plain Draft groups; it
builds an Arch tree:

```
Site
 └ Building (<project name>)
    ├ Plans      (group, FolderPlans)    → one Level per plan
    ├ Facades    (group, FolderFacades)  → one Level per facade
    ├ Sections   (group, FolderSections) → one Level per section
    └ Layout     (group)                 → one Page per printed element (v0.15.2)
```

The three intermediate `Plans`/`Facades`/`Sections` containers are still plain
`App::DocumentObjectGroup`s (`FolderPlans` etc., labels `Plans`/`Facades`/`Sections`,
emitted only for types present). `Layout` (also a plain group; only emitted
when `page_template` is set) holds every element's `<name> Page` — see
"Pages live in a shared Layout group" below — and is filed under `Building`
**last**, so it always sits at the bottom regardless of the other groups.
Each **element** (plan, facade or section) is now an
**Arch Level** (`Arch.makeBuildingPart`) named after the element (`UG`, `EG`, `1. OG`,
`FN`, `AA`, …) — prefixed with a drawing number when the element has
`include_layout=True` (e.g. `104 1. Obergeschoss`; see "Per-element opt-in
and plan numbering" above, v0.15.0) — filed under the group matching its
`type`. So the tree is `Sections > AA > (image + datum + section line)`. The
global `Z0Line` is filed directly under the `Building` (it spans all
sections, so it sits alongside the type groups rather than inside any one
Level).

**Why a Level (BuildingPart) per element:** double-clicking a Level activates it as the
current container, so any Draft/BIM geometry the user draws afterwards is filed inside
that Level automatically — the BIM grouping benefit that replaced the old Draft-group
workflow. Plans are flagged IFC `Building Storey`; facades/sections are generic Levels.

Plan Levels contain **1 image + 1 datum**; facade/section Levels contain
**1 image + 1 datum + 1 section line**. A datum is a single object holding
**both** Datum A and Datum B as independent black **crosses** (merged into
one object in v0.15.0, previously two separate objects — one row saved per
element in the tree) — each cross is one horizontal + one vertical line
through its centre (each line 4 m long) with its own centre vertex as the
snap point. Plans and facades/sections use the identical datum
representation.

**Naming** (no underscores anywhere — labels use spaces):
- Level label = element name, optionally prefixed with its drawing number
  (e.g. `FW`, `104 Slab OG`); no "Plan/Section/Facade" prefix. The rendered
  PNG on disk carries the same number prefix in its filename when
  `page_template` is set (`cli.py`; v0.16.0 — see "Shared numbering + numbered
  PNG filenames" below), including a 900+ number for elements with no page
  at all, so the file and the Level label always agree.
- Site label = `Site`; Building label = `project_code` if set, else project
  name (fallback `Building`) — v0.15.0
- Image (`Image::ImagePlane`) label = `<name> Image` (suffixed so it never collides
  with its same-named parent Level — Levels are matched by a stable identity
  key, see `_find_by_key` below)
- Datum label = `<name> Datum` (one object, both crosses; was `<name> Datum A`
  / `<name> Datum B` before v0.15.0)
- Section line label = `<name> Section Line`
- Internal Names of the geometry are alphanumeric, no spaces/underscores
  (`FWImage`, `FWDatum`, `FWSectionLine`); the Z=0 line is `Z0Line` /
  label `Z0 Level`. Arch container Names (Site/Building/Levels) are FreeCAD-assigned
  (not controllable), so those objects are upserted by a hidden `C2SKey` custom
  property via `_find_by_key` (v0.15.0; was Label matching via `_find_arch` — moved
  off Label because a Level's Label can now carry a plan number that shifts across
  reorders, see below), which only matches objects carrying an `IfcType` property
  (never the geometry inside a Level). `_find_by_label` (the old Label-matching
  logic) is kept as a one-time migration fallback for documents built by
  pre-v0.15.0 macro runs.

*Plan Levels:*
- `Image::ImagePlane` — fully opaque, non-selectable in viewport
- `<name> Datum` — both crosses: Datum A at the plan bbox bottom-left outset,
  Datum B at the top-right outset

*Facade/section Levels:*
- `Image::ImagePlane` — fully opaque, non-selectable in viewport (Band 3)
- `<name> Datum` — both crosses: Datum A and Datum B are the plan's Datum A/B
  world points, rigidly mapped into this section's frame (Band 2)
- `<name> Section Line` — the P1→P2 pick laid horizontal on the Band-2 centreline
  (black, width 3), from P1 (u=0) to P2 (u=pick length)

The mapping is the rigid transform that lays the section line horizontal
(`u_hat` → +X, P1 at perp=0). Being rigid, `|A−B|` is identical on the plan and
on the section, so the two datum pairs have the **same separation** and can be
overlaid by rotation. The section datums spread diagonally around the section
line, mirroring the plan's bbox diagonal.

**Geometric guarantee:** `|plan.A − plan.B| = |section.A − section.B|`, and the
rotation that maps `A→A, B→B` is exactly the angle that levels this section's
`u_hat`. So snap-move + snap-rotate aligns the plan copy precisely.

**Workflow — align plan to a facade/section:**
1. Copy the plan Level (Ctrl+D → Duplicate).
2. Draft Move: snap plan-copy Datum A onto the section's Datum A.
3. Draft Rotate around A: align plan-copy Datum B to the section's Datum B.
4. The plan copy lands exactly aligned to that section's plane.

The macro is idempotent: re-running updates existing objects in place, adds new
ones, never duplicates. Objects removed from TOML must be deleted manually.

**`run --only <name>` (GUI "Process selected") merges, not replaces.**
`cli._merge_images()` rebuilds the full image list in project order: freshly
rendered metadata for the processed item(s), previous `sections.json` metadata
for everything else. So the regenerated macro keeps every other image in place —
processing one section no longer shifts it (the layout is computed from ALL
images present, so a lone-image `sections.json` would reposition it). The GUI
passes `--only` for "Process selected"; the cloud is still fully re-read.

### Macro structure (freecad_macro.py)

Helpers in the generated macro:
- `_find_by_key(key)` (v0.15.0, was `_find_arch(label)`) — find an existing Arch
  container (Site/Building/Level) by its hidden `C2SKey` custom property; only
  matches objects with an `IfcType` property (so it never grabs the geometry
  inside a Level). Used for idempotent upserts of Arch objects, whose internal
  Names FreeCAD assigns and we can't control — keyed off `C2SKey` rather than
  Label so a Level's displayed Label can carry a plan number that shifts
  across reorders without losing track of the object.
- `_find_by_label(label)` (v0.15.0) — the old Label-matching lookup, kept only
  as a one-time migration fallback: adopts (sets `C2SKey` on) a pre-v0.15.0
  document's existing objects instead of duplicating them.
- `_adopt_key(obj, key)` / `_set_str_props(obj, values)` (v0.15.0) — set the
  `C2SKey` identity property / a batch of metadata fields, preferring an
  existing property of that name over creating a custom one (see "Metadata
  prefers existing BIM fields over custom ones" above).
- `_upsert_site(label, info)` (v0.15.0, `info` added in v0.15.1) — `Arch.makeSite`;
  `info` maps the project address onto Site's native `Address`/`PostalCode`/`City`
- `_upsert_building(label, legacy_label, info)` (v0.15.0, `legacy_label`/`info`
  added) — `Arch.makeBuilding`; `info` is the reference-only property dict
- `_upsert_level(key, label, legacy_label, storey=False, plan_number=None, plan_name="")`
  (v0.15.0, `key`/`legacy_label`/`plan_number`/`plan_name` added) —
  `Arch.makeBuildingPart`; `storey=True` sets IfcType `Building Storey` (plans)
- `_upsert_group(name, label)` — plain `App::DocumentObjectGroup` (the type folders)
- `_upsert_plane(name, label, filepath, cx, cy, cz, xsize, ysize)` — image plane (flat, no rotation)
- `_upsert_datum_pair(name, label, ax, ay, bx, by, cz, arm_mm)` (v0.15.0, was
  `_upsert_datum` — one cross, called twice per element) — both Datum A and
  Datum B as black crosses (2 lines each, each 2·arm_mm long) + their own
  centre vertex (snap point), in a single object
- `_upsert_line(name, label, x1, y1, x2, y2, cz, color, width)` — coloured line (used for both the Z0 Level line and per-element section lines)
- `_upsert_draft_view(name, page, source_group, scale)` (v0.15.0) — a
  `TechDraw::DrawViewDraft` on the page, `Source=[source_group]`
- `_nest(parent, *children)` — file children into a group-like parent (Site / Building
  / type group / Level) via `addObject`, falling back to `Arch.addComponents`. Replaces
  the old `_add_to_group`. Container placements are left at identity so the flat layout
  is preserved (a BuildingPart would otherwise offset its children by its placement).

The macro `import Arch` is wrapped in try/except: if the BIM workbench is unavailable
it prints an error and the Arch upserts become no-ops (geometry still imports).

`_ident(name)` (generator side) strips a name to alphanumerics for FreeCAD-safe
internal object Names.

Layout constants in `freecad_macro.py` (generator side, not in generated code):
- `_Z_FLAT_MM = -100.0` — Z elevation of all images
- `_Z_LINE_LIFT_MM = 1.0` — the Z0 Level line sits at `_Z_FLAT_MM + 1` (it
  crosses every image, so it must be ABOVE the opaque image planes or FreeCAD
  hides it; datums/section lines never overlap an image and stay at
  `_Z_FLAT_MM`) — v0.12.0
- `_CROSS_OFFSET_MM = 800.0` — gap from plan/image bbox edge to datum centre
- `_GAP_BETWEEN_MM = 1000.0` — horizontal gap between adjacent facade/section columns (full datum-cross extent so crosses never overlap)
- `_GAP_PLAN_MM = 3000.0` — vertical gap between each band (plans → datums, datums → images)
- `_DATUM_ARM_MM = 2000.0` — half-length of each datum cross line (→ 4 m lines)

**All four spacing constants scale with project size.** At generation time
`generate_macro` computes `char_size` = the largest content dimension (plan bbox
extents + every image's width/height, in mm) and `scale = char_size / _REF_SIZE_MM`
(clamped to `_MIN_SCALE = 0.15`); the four constants above are then multiplied by
`scale`. So they are calibrated for a project ~`_REF_SIZE_MM = 30000` mm (30 m)
across (scale = 1) and a small room renders compact while a large site spreads out
by the same proportions. The datum-cross arm is the scaled `arm` value, baked into
the generated `_upsert_datum` default so plan and section crosses share it
(preserving the `|A−B|` separation guarantee).

## FreeCAD drawing workflow

1. **Run macro** — all images appear flat in top view at Z=-10cm
2. **Work in Top view** (View → Standard Views → Top, or numpad 2)
3. **Double-click the element's Level (BuildingPart)** in the model tree (activates
   it — shown bold). It lives under `Building > Plans/Facades/Sections`.
4. Draw with Draft/BIM tools → objects are filed inside that Level at Z=0 (or set WP
   manually)
5. **Double-click document root** when done (deactivates the Level)

The ImagePlane has `Selectable = False` — it is click-through in the viewport.
Use the model tree to hide/show it (Space key).

Heights align across all facades and sections: the Y coordinate in the flat layout
equals real-world Z (plus a constant offset common to all elements). Draw a
horizontal reference line at any window/slab height and it will cross all facades
and sections at the correct elevation.

## Exports: layout.py + DXF + IFC + macro (v0.10.0, extended v0.11.0)

**`layout.py` is the single source of the flat-layout geometry.**
`compute_layout(meta)` / `load_layout(sections.json)` turn the rendered-image
metadata into a `Layout` of frozen placement primitives (all mm):
`ElementLayout(name, kind, image: ImagePlacement, datum_a/b: DatumCross,
section_line: LinePrim|None)` in sections.json order, plus `z0_line` and the
scaled datum `arm`. The band math (plan bbox, scale factor, `datum_zero_y`,
`image_zero`, per-column `fp1_x`) moved here verbatim from `freecad_macro.py`;
the layout constants (`_Z_FLAT_MM`, `_GAP_*`, …) and `_ident()` live here and
are re-exported by `freecad_macro` for back-compat. Three emitters consume a
`Layout`:

- **`freecad_macro.render_macro(layout, warnings=None)`** — the .FCMacro text
  (unchanged behaviour; `generate_macro` = `load_layout` + `render_macro`).
  Output is pinned **byte-for-byte** by golden files in `tests/data/`
  (fixtures + `golden*.FCMacro`, `tests/test_layout.py`) — the golden
  fixtures' image paths are deliberately nonexistent (`/nonexistent/proj/…`),
  which is exactly the case `_prepare_image` below passes through unchanged,
  so this pinning still holds. Regenerate goldens ONLY for a deliberate,
  reviewed macro-template/layout change — never to make a refactor pass.
  **Decode budget (v0.13.9):** FreeCAD's own `Image::ImagePlane` loads
  through the same Qt image machinery as QCAD/LibreCAD (see the DXF decode
  budget below) and hits the identical ~128 MB decoded-image ceiling — an
  oversized image doesn't error, it silently renders as a **blank/white
  rectangle** in the 3D view. This went unnoticed until `cell_size` dropped
  from 5 mm to 2 mm (a facade render like ~14000×6800 px is ~293 MB decoded,
  well past the ceiling; the same facade at 5 mm, ~5600×2700 px, is ~58 MB,
  comfortably under it — so this was never triggered before). `_prepare_image`
  (module-local to `freecad_macro.py`, not shared with `dxf_export.py`'s
  version — same logic, `_CAD_DECODE_BUDGET = 96 MB`, deliberately
  duplicated rather than factored out for two consumers) writes a
  downsampled `<name>_fcview.png` sidecar (mtime-cached) next to the
  original when it's oversized, and the macro references that instead; the
  full-resolution PNG is untouched. `generate_macro`/`render_macro` now
  return the sidecar warnings (`generate_macro(...) -> list[str]`, was
  `None`); both `cli.py` call sites (`run`, `export macro`) print them the
  same way as the DXF/IFC warnings (`[WARNING] …`, to stderr). A missing/
  unreadable source PNG is left completely alone here (returns the original
  path) — `_upsert_plane` already reports that case at macro-execution time,
  inside FreeCAD itself.
- **`dxf_export.write_dxf(layout, dxf_path)`** — the combined sheet: DXF
  R2010, `$INSUNITS=4` (mm), one layer per element (sanitized/de-duplicated)
  + a `Z0` layer. Images are `IMAGE`/`IMAGEDEF` entities referencing the PNGs
  **relative to the DXF file** (`sections/EG.png` from a project-root DXF →
  portable folder); insert point is the image's bottom-left (layout stores
  centres). Datum crosses = 2 LINEs + a POINT; everything flat at **z=0**
  (the macro's Z=−100 mm is a FreeCAD-only stacking trick). Missing PNGs warn
  but still write the reference.
  **CAD decode budget (v0.11.0):** Qt-based CADs (QCAD, LibreCAD) silently
  refuse raster images whose *decoded* size exceeds Qt's allocation limit
  (~128 MB — e.g. a 12000×6000 RGB render; verified with a headless QCAD
  probe, which is why large facade/section images showed nothing while small
  plan images displayed). `_prepare_image` estimates the decoded size
  (1 B/px greyscale, 4 B/px colour) and above `_CAD_DECODE_BUDGET` (96 MB)
  writes a downsampled `<name>_dxfview.png` sidecar next to the original
  (mtime-cached) and references that instead; the full-resolution PNG is
  untouched. `PIL.Image.MAX_IMAGE_PIXELS` is disabled in this module (our
  renders routinely exceed PIL's decompression-bomb limit). FreeCAD's own
  DXF *importer* ignores IMAGE entities entirely — that is inherent to
  FreeCAD; use the macro for FreeCAD.
- **`dxf_export.write_dxf_split(layout, out_dir)` (v0.11.0)** — one DXF per
  element written into the sections folder next to the PNGs, image referenced
  by **basename only** (the most portable convention; matches PointCab's
  per-slice exports). Verticals are in element-local coordinates — P1 at X=0,
  real-world Z=0 at Y=0 with a local `Z0` line (the element's sheet anchor
  `(anchor_x, anchor_y) = (fp1_x, image_zero)` is stored on `ElementLayout`
  for exactly this translation); the datum pair keeps its sheet-frame offset
  below the image so |A−B| plan alignment still works. Plans keep real-world
  XY and get no Z0 line. `export dxf` writes sheet + split by default;
  `--no-split` opts out.
- **`ifc_export.write_ifc(layout, ifc_path)` (v0.11.0)** — IFC4 via
  **ifcopenshell** (core dep; written directly — the FreeCAD 1.1 Flatpak
  ships only a disabled IfcOpenShell stub, so routing through freecadcmd was
  rejected). Hierarchy mirrors the macro: IfcProject → IfcSite "Site" →
  IfcBuilding (project name) → one **IfcBuildingStorey per element** (its
  `Description` carries the kind "plan"/"facade"/"section"), Z0 Level at
  building level. Each storey holds a textured image quad
  (IfcBuildingElementProxy with a 2-triangle IfcTriangulatedFaceSet +
  IfcImageTexture/IfcIndexedTriangleTextureMap, URL relative to the IFC) and
  IfcAnnotation polylines for datum crosses / section line. The
  IfcSurfaceStyle carries BOTH an `IfcSurfaceStyleRendering` (white, opaque —
  v0.12.0; implementations build the material from the rendering entry and
  modulate it with the texture, without it the quad stays untextured grey)
  and the `IfcSurfaceStyleWithTextures`. Texture rendering is
  viewer-dependent (Bonsai/BlenderBIM renders it — requires Material
  Preview/Rendered viewport shading and the IFC placed so the relative
  `sections/*.png` URLs resolve; many viewers only show the quad), so each
  storey also gets an IfcDocumentReference to its PNG. Length unit = mm; all
  geometry flat at z=0 (same coordinates as the DXF sheet). Output passes
  `ifcopenshell.validate` with zero errors.

**A headless-FreeCAD `.FCStd` export (`freecad_export.py`, `export freecad`,
GUI "Export FreeCAD (.FCStd)…") existed from v0.10.0 through v0.12.0 and was
removed:** the `.FCMacro` already gets any FreeCAD user to a ready-to-trace
document in one Macro > Execute, so the second, one-shot-snapshot artifact
(plus its `flatpak-spawn --host` sandbox permission and headless GuiDocument.xml
synthesis) was redundant maintenance surface. If a user wants an actual
`.FCStd`, they open the macro in FreeCAD and Save As.

**CLI**: `cloud2section export dxf|ifc|macro <toml> [-o out]`. All are pure
transforms of the existing `sections.json` (no cloud access) and error
helpfully if it doesn't exist yet. Defaults land at the project root as
`<Project>.dxf` / `.FCMacro` (`proj.name.replace(" ", "_")`, same
rule as `run`'s macro).

**GUI**: **File → Export** submenu (moved from a top-level menu in v0.11.0;
`self._export_menu` is created inside the File block and populated in the
export block of `_build_menu`): Export DXF… / Export IFC… / Export FreeCAD
Macro. `_run_export(kind)` saves the
project, then `_ensure_ready_for_export` computes staleness
(`_stale_export_names`: names missing from sections.json, PNG files missing on
disk, or in the background queue's dirty/inflight sets) and offers to render
first — the export is chained behind that foreground render via
`_pending_export` in `_on_proc_done`, so exports never use silently-stale
images. Exports run on a **dedicated `_export_proc`** QProcess (`python -m
cloud2section export …`); DXF/IFC get an overwrite-confirmation dialog (macro
never prompts — regenerating it is the status quo of every run); all three
only use the status bar (no modal progress dialog — that was FCStd-only,
removed with it). Unlike the idempotent macro, DXF/IFC are one-shot
snapshots — re-export after changes.

## Print pages (TechDraw, v0.14.0; title-block dialog split out in v0.14.1;
## project code, per-element opt-in, plan numbering, merged datums in v0.15.0;
## DraftView/scale/Site-metadata fixes and dialog grouping in v0.15.1;
## user-selectable scale, shared Layout group, dash-safe filenames in v0.15.2;
## Title Block dialog Save/Cancel staging + bigger default size in v0.15.3;
## shared numbering + numbered PNG filenames + 900+ range in v0.16.0)

Every element (plan, facade, section) can additionally get its own
**TechDraw page** in the generated macro, bound to an A3-landscape SVG
title-block template with its editable text fields filled in — the
company's own `Templates/ScanArc Template-Layout_A3.svg` is the reference
template. This is opt-in and fully backward compatible: a project that
doesn't set `page_template` gets byte-identical per-element macro output to
before this feature existed (only the shared `_MACRO_HEADER` text — new
helper function definitions — changed, which is why the golden `.FCMacro`
tests needed a deliberate regeneration alongside this change).

**TOML fields** (all optional, all under `[project]`; see the schema
above): `page_template` (path to the SVG template, relative to the TOML —
its presence is what turns page generation on at all), `project_code`
(3-letter code; short Building BIM object label + first field of the
composite drawing-number text, v0.15.0), `project_title`, `building_name`,
`project_street`, `project_town`, `owner_name`, `owner_address1`,
`owner_address2`, `plan_type` (one of `project.PLAN_TYPES`), `drawn_by`,
`drawn_date` (a `"DD/MM/YYYY"` display string), `scale` (one of
`project.SCALE_OPTIONS`, default `"1:100"`, v0.15.2). Threaded through
`project.Project` → `cli.py`'s two `generate_macro(...)` call sites (`run`,
`export macro`) → `freecad_macro.generate_macro`/`render_macro`'s optional
`proj` parameter. **Per-element `include_layout` (v0.15.0)** — a plain bool
on `SectionDef`/`PlanDef`, default `False` — is the separate opt-in that
actually gates whether *this* element gets a page at all (see "Per-element
opt-in and plan numbering" below); `page_template` alone is no longer
sufficient, unlike v0.14.x where every element got a page.

**`project_title`/`building_name` are deliberately independent of
`proj.name`** (v0.14.1; they reused `proj.name` in the initial v0.14.0 cut).
`proj.name`/`state["project"]["name"]` is the file-facing identifier (TOML
base name, macro filename, Arch Building label — labelled **"File name:"** in
`ProjectInfoDialog`, renamed from "Project name:" for exactly this reason);
`project_title`/`building_name` are what actually gets printed on the title
block and can differ freely from the file name.

**GUI (split in v0.14.1)**: `ProjectInfoDialog` (**Window → Project
Information**) is read-only again — file name, TOML path, output folder,
cell size, render mode, counts, clouds. All title-block/print-template
fields moved to their own **`TitleBlockDialog`**, opened via **File → Title
block info…** (`gui.py`, action added directly below "Add Cloud…", with a
separator between them, v0.15.1 — in the File menu;
`MainWindow._titleblock_dlg` / `_show_title_block_info`, same non-modal
refresh-then-show pattern as `_show_project_info`). Its `QLineEdit` fields
(project code, project title, building name, project street/town, owner
name/address×2, drawn by) stage on `editingFinished`; the `QComboBox`es
(type of plan, scale) stage on `currentTextChanged`; the `QDateEdit`
(`dd/MM/yyyy` display format, calendar popup) stages on `dateChanged`. The
template path uses a "Browse…" button mirroring `_relink_cloud`'s
`QFileDialog.getOpenFileName` shape, stored relative to the TOML via the
existing `_store_cloud_path`. `_default_state()`/`_load_state_from_toml`
default `drawn_date` to today (`_today_ddmmyyyy()`) and `plan_type` to
`PLAN_TYPES[0]` ("Gebäudeaufnahme") when unset, so a brand-new or
never-touched project still shows sensible values in the dialog.

**Edits are staged, not committed live (v0.15.3).** Every field handler
above writes into `self._pending` (a local `dict`, a shallow copy of
`state["project"]` reset by `refresh()` every time the dialog is (re)opened)
instead of `self.parent()._state["project"]` directly. A `QDialogButtonBox`
(`Save` | `Cancel`, replacing the previous single "Close" button) is the only
way pending edits reach the main window: `Save` (`_on_save`) merges
`self._pending` into `main._state.setdefault("project", {})` and calls
`main._mark_dirty()` once, then `self.accept()`; `Cancel` (`_on_cancel`) just
`self.reject()`s — `_pending` is discarded, `main._state` is never touched.
Closing the dialog any other way (titlebar X, Escape) also calls Qt's default
`reject()`, so it behaves like Cancel too — there's no path that silently
commits an edit outside the Save button. This replaced the original v0.14.1
behavior where every field wrote straight into `main._state` + marked the
project dirty on every keystroke/selection change, with no way to back out
of an in-progress edit short of manually re-entering the old value.
`refresh()` re-syncs `_pending`'s `drawn_date`/`plan_type`/`scale` from the
widgets themselves (not verbatim from `proj.get(...)`) right after setting
each widget's fallback-defaulted value, so an unmodified dialog's `Save`
commits exactly what's displayed — including a freshly-applied default — not
a raw/absent value from `state["project"]`.

**Bigger default size (v0.15.3).** `self.resize(560, 640)` on top of the
existing `setMinimumSize(420, 480)` floor — the three-group layout felt
cramped at the old implicit (minimum-driven) size, especially for the
longer address/owner text fields.

**Fields are grouped into three `QGroupBox`es (v0.15.1)**: **Project**
(project code, project title, building name, project street, project town),
**Owner** (owner name, owner address 1/2), **Drawing** (drawn by, date, type
of plan, **scale** [v0.15.2], template SVG) — purely visual, no change to how
each field commits or to `refresh()` (still one `self._fields` dict keyed by
TOML field name, populated by a shared `_text_field()` closure regardless of
which group's `QFormLayout` it's added to; the Scale `QComboBox` itself
follows separately, wired exactly like `plan_type`/`_plan_type_combo` — see
"Scale is user-selectable" above).

**What ends up on the SVG template.** `freecad:editable="FieldName"`
attributes were added to twelve of the template's `<text>` elements (eleven
in v0.14.0 + `PlanNr` in v0.15.0; plus an `xmlns:freecad` declaration on the
root `<svg>`), matched against the FreeCAD TechDraw scripting API
(`TechDraw::DrawSVGTemplate.EditableTexts`, an `App::PropertyMap`; verified
directly against FreeCAD's own `ISO/A3_Landscape_ISO5457_advanced.svg`
production template, not just the wiki):

| Template text (original)      | `freecad:editable` name | Source                                       |
|--------------------------------|--------------------------|-----------------------------------------------|
| "Project name"                 | `ProjectName`            | `proj.project_title`                          |
| "Project Street"                | `ProjectStreet`          | `proj.project_street`                         |
| "Project Town"                  | `ProjectTown`            | `proj.project_town`                           |
| "Bauherr name"                  | `OwnerName`              | `proj.owner_name`                             |
| "Bauherr adress" (1st)          | `OwnerAddress1`          | `proj.owner_address1`                         |
| "Bauherr adress" (2nd)          | `OwnerAddress2`          | `proj.owner_address2`                         |
| "Building name"                 | `BuildingName`           | `proj.building_name`                          |
| "Plan name" (big text)          | `PlanName`               | the element's own name (e.g. `"AA"`), never the number |
| "Gebäudeaufnahme" caption       | `PlanType`               | `proj.plan_type` (one of `PLAN_TYPES`)        |
| "Gezeichnet von LC 01.09.2019"  | `DrawnInfo`              | `f"Gezeichnet von {drawn_by} {drawn_date}"`   |
| "Masstab 1:50"                  | `Scale`                  | `proj.scale` (GUI dropdown, e.g. `"1:100"`)   |
| "Plan Nr. XXX 3 100 EG S A3 1:50" | `PlanNr` (v0.15.0)    | `f"{project_code} {number} {name} A3 {scale}"` |

`DrawnInfo` combines two distinct GUI fields (drawn-by, date) into the one
existing composite template text node rather than splitting that node's SVG
geometry into two independently-positioned `<text>` elements — safer than
guessing new x/y offsets inside a `rotate(-90)` block without visual
feedback in the actual template. Left untouched (no `freecad:editable`,
static): the "Bauherr" caption, the whole ScanArc company block, "Grösse ISO
A3" — fixed company identity or boilerplate outside this feature's scope
(the PaperSize component of `PlanNr` is hardcoded `"A3"` in Python, not read
from this static text — the template only ever ships at A3). `freecad:autofill`
(FreeCAD's own interactive Extras ▸ Autofill command) is deliberately **not**
used anywhere — we set `EditableTexts` directly and deterministically at
generation time instead, since the macro runs unattended.

**Scale is user-selectable, not estimated (v0.15.1: fixed default; v0.15.2:
GUI dropdown).** v0.15.0 shipped `_suggest_scale(width_mm, height_mm)`, which
picked the largest of a couple of standard ratios that fit the element's raw
image size into a nominal usable print area — but the real print scale is
whatever's actually set on the page's DraftView in FreeCAD (below), which
doesn't exist yet at generation time to measure against, so the estimate was
never more than a guess. Removed entirely. In its place: `proj.scale`, one of
`project.SCALE_OPTIONS = ("1:100", "1:50")` (default `"1:100"`), set via a
**Scale** `QComboBox` in the Title Block dialog's Drawing group (same wiring
pattern as `plan_type`/`_plan_type_combo`: `currentTextChanged` → `_state
["project"]["scale"]` → `_mark_dirty()`; TOML key `scale`). Drives both the
title-block `Scale` EditableText (verbatim, e.g. `"1:100"`) and the
DraftView's numeric `Scale` via `_scale_denominator(proj.scale)` (parses the
`"1:N"` string to `N`, `1/N` for the FreeCAD property) — the same parsed
value feeds both, so they can't diverge. `_DEFAULT_SCALE = "1:100"` is the
fallback used only when `proj` is `None` or `proj.scale` is unset (matches
`SCALE_OPTIONS[0]`).

**Per-element macro objects** (only emitted when `page_template` is set AND
that element's `include_layout=True`, v0.15.0 — see "Per-element opt-in and
plan numbering" below), nested inside that element's existing Level
alongside its image/datum/line: a `<name> To print` `App::DocumentObjectGroup`
(`_upsert_group`, unchanged helper) that starts **empty** — this is
deliberately *not* auto-populated from the render. The user drafts/traces
the drawing by hand over the rendered PNG (the same manual workflow as
"FreeCAD drawing workflow" above) and files their own Draft/Sketch content
into this group; the macro's job is only to get a filled-in title-block page
— with a live view of that group already on it — ready and waiting. **This
group is the one and only page-related object still inside the Level** — the
Page itself moved out in v0.15.2, see "Pages live in a shared Layout group"
below.

**The red "Trace bbox" tracing-guide rectangle (`_upsert_rect`) was removed
in v0.15.0** — superseded by the DraftView (below), which shows the actual
traced content directly on the page instead of a static placeholder outline.

A `<name> Page` `TechDraw::DrawPage` + `<name> Page Template`
`TechDraw::DrawSVGTemplate` (`_upsert_page`) round out the picture: get-or-
create by internal name (same idiom as `_upsert_plane`), `Template.Template`
set to the resolved absolute template path, and `EditableTexts` refreshed
every run by merging the computed field values into whatever FreeCAD itself
already populated from the template on load. **The Page's `Label` is set to
the same composite `PlanNr` string** (v0.15.0, not `"<name> Page"`) so that
FreeCAD's own File → Export PDF dialog suggests that name — this is the
extent of PDF-filename support; there is no automated CLI/freecadcmd PDF
export (deliberately not reintroduced, see "Exports" below on why headless
FreeCAD driving was dropped in v0.13.0). **`PlanNr`'s `":"` is replaced with
`"-"` (v0.15.2)** — a raw colon is unwelcome/invalid in exported PDF
filenames on most platforms, and since this string doubles as the Page's
Label it drives that filename; only the scale segment ever contains a colon
(e.g. `"1:100"` → `"1-100"`), so `plan_nr.replace(":", "-")` covers it. The
separate standalone `Scale` EditableText field is unaffected and keeps the
normal `"1:100"` colon form — it isn't used as a filename.

**A `<name> DraftView` `TechDraw::DrawViewDraft` (v0.15.0)** is added to the
page, `Source=<name> To print`, `Scale=1/_scale_denominator(proj.scale)`, via
`page.addView(...)` — confirmed correct against a real generated `.FCStd` in
FreeCAD 1.1.1. Because the "To print" group starts empty, the view starts
empty too — it fills in live as the user files Draft/Sketch content into that
group, with no further FreeCAD-side setup.

**`Source` is a SINGLE `App::PropertyLink`, not a list (fixed in v0.15.1).**
v0.15.0 shipped `view.Source = [source_group]`; `TechDraw::DrawViewDraft`
only ever accepts one linked object, so assigning a list raised a `TypeError`
that the surrounding `try/except` silently swallowed — which also skipped
`view.Scale = scale` and `page.addView(view)` (both after it in the same
`try`), since they never ran once the exception fired. Confirmed empirically:
a macro run before this fix left the `DrawViewDraft` objects sitting at the
document root with `Source=""`, `Scale=1.0`, and `Views` empty on their
Page — created but completely disconnected. Fixed to `view.Source =
source_group` (no brackets); `Source` accepting a Group and rendering its
children is standard `DrawViewDraft` behavior, also now confirmed via the
same `.FCStd` inspection.

**`view.X = -30.0` (v0.15.2) was wrong: `DrawViewDraft.X`/`.Y` are absolute
page coordinates, not page-centre-relative offsets — fixed to `X=180.0`,
`Y=150.0` in v0.20.6.** The v0.15.2 reasoning (title block sits on the
page's right edge, ~6cm wide, so nudge the view left by half that to read
as centred in the remaining space) was directionally right but assumed
`X=0`/`Y=0` meant page centre. It doesn't: a `TechDraw::DrawPage`'s
coordinate origin is its bottom-left corner (A3 landscape = 420x297 mm), so
`X=-30.0` put the view's centre almost exactly on the page's *left edge*
(barely off `X=0`) instead of 3 cm left of true centre — reported as every
"To print" viewport reading as flush against the left edge of the page.
Fixed to absolute page coordinates: `X=180.0` (page-centre 210, minus the
intended 3 cm for the title block) and `Y=150.0` (page-centre is 148.5;
150 is the deliberately-rounded value that looked right) — see
`_upsert_draft_view`'s own docstring. `Y` was previously left unset
(defaulting to `0.0`, the page's *bottom* edge) on the same mistaken
page-centre-relative assumption; it is now set explicitly alongside `X`.

**`view.X`/`view.Y` were still being silently overridden after the v0.20.6
fix, because they were set *before* `page.addView(view)` (v0.20.7 fix).**
Reported symptom: with `X=180.0` explicitly set, the view still showed up
at X=21 cm — exactly `210.0`, the page's true mathematical centre (half of
420 mm), not the intended 3 cm left of it. Root cause: `page.addView(view)`
re-centres a freshly-added view on the page as TechDraw's own default
auto-placement for a view with no prior position, which runs *after* this
function's `view.X = 180.0` line and overwrites it. `Y` happened to look
"centred" anyway, since TechDraw's auto-centre Y (148.5) and the intended
Y=150.0 are only 1.5 mm apart — coincidentally close enough to look right
even while being silently clobbered the same way X was. Fixed by moving
both assignments to *after* `page.addView(view)`, so they are the last
write and can no longer be overridden by it.

## Pages live in a shared "Layout" group, not inside Levels (v0.15.2)

Every element's `<name> Page` (+ its Template, and its DraftView once
`page.addView` claims it as a tree child) used to be nested inside that
element's own Level, alongside its image/datum/"To print" group. They now
all file into one shared `App::DocumentObjectGroup` named `Layout`, directly
under the `Building` — **not** inside any Level. Only the `<name> To print`
group (where the user's own hand-drafted content goes) stays inside the
Level; everything else page-related moved out.

`_nest(_level, _page)` → `_nest(_layout, _page)` is the only per-element
change (`render_macro`'s per-element loop); `_layout` itself
(`_upsert_group('Layout', 'Layout')`) is created once, right after the
Plans/Facades/Sections type-group block — early enough to be in scope for
every element's loop iteration — but its own `_nest(_building, _layout)`
call is deferred to the very **end** of `render_macro`, after the Z0 Level
line's. Since a `Group`'s FreeCAD-tree position is determined by *when* it's
added to its parent's `Group` array (not when the object itself was
created), this makes `Layout` land at the **bottom** of `Building`'s
children regardless of how many elements/pages it ends up holding. Emitted
only when `page_template` is set (an unset `page_template` still gets
byte-identical output to before print pages existed at all — same guarantee
as everywhere else in this feature).

## Per-element opt-in and plan numbering (v0.15.0)

Getting a print page is now **opt-in per element**, not automatic whenever
`page_template` is set: `SectionDef`/`PlanDef.include_layout` (TOML:
`include_layout = true`, default `false`) gates the entire page/`To
print`/DraftView block for that element — an excluded element still gets
its normal image/datum/Level (fully traceable), it just has no title-block
page or plan number. **This changed default behavior for existing projects**
— one that already had `page_template` set will generate **zero** pages
after upgrading, until `include_layout` is explicitly checked per element
(GUI: the "Include layout" checkbox in each Facade/Section/Plan's props
panel, in the overrides group next to Render mode).

**Numbering**: plans start at 100, facades at 200, sections at 300, assigned
sequentially in **list order** (`proj.plans`/`facades`/`sections` — the same
order as the TOML `[[...]]` arrays and the GUI tree), skipping any element
with `include_layout=False` (excluded elements consume no *layout* number —
see the 900+ range below for what they do get). `project.compute_drawing_numbers`
computes this **fresh on every call, never persisted** — so reordering
elements in the tree and re-running the macro is what updates all the
numbers; there is no stored number to go stale. The number becomes the
Level's displayed `Label` prefix (`f"{number} {name}"`, e.g. `"104 1.
Obergeschoss"`) and the second field of the `PlanNr` composite text — but
**never** the `PlanName` EditableText, which always stays the bare element
name (see the table above).

**Shared numbering + numbered PNG filenames (v0.16.0).** The numbering logic
used to live only in `freecad_macro.py` (as `_number_table`, one call per
kind/base). It moved to `project.compute_drawing_numbers(proj)` — a single
function returning `{"plan": {name: number}, "facade": {...}, "section":
{...}}` — so `cli.py` can use the *same* numbers to name the rendered PNGs,
not just `freecad_macro.py` to label the Levels. Two consumers, one number
per element, no drift possible between "what the Level says" and "what the
file is called". `compute_drawing_numbers` assigns the 100/200/300 numbers
exactly as before for `include_layout=True` elements, **plus** a single
shared 900+ range for every other element (walked in facade → section →
plan order, matching `cli.py`'s own render-job order) — so an element
without a print page still gets a distinct, stable filename number instead
of a bare, un-numbered `name.png`, without that number ever polluting the
100/200/300 layout sequences or appearing on a Level label/`PlanNr` (see
`render_macro`: it reads a `number` for an element only when that element's
own `include_layout` is true, ignoring the 900+ half of the dict entirely
for everything else).

In `cli.py`'s `run()`, `numbers = compute_drawing_numbers(proj) if
proj.page_template else None` — filenames are only numbered when there's a
print template to number them *for* at all, same "moot without a template"
gating `freecad_macro.py` already applied to Level labels. Each render job's
`file_stem` kwarg (`_process_vertical`/`_process_plan`, threaded separately
from `name` — `name` stays the plain element identity used everywhere else:
sections.json `name`, GUI dirty-tracking, `--only` matching) becomes `f"{n}
{name}"` when numbering is on, else `None` (→ falls back to the plain
`name`). Because `sections.json`'s `filepath` is whatever `png_path` was
actually written to, the macro/DXF/IFC exporters pick up the numbered
filename automatically via `layout.py`'s `ElementLayout.image.filepath` — no
separate update needed on that side. Numbers are recomputed fresh from the
*current* TOML on every `run` (including a partial `--only` render), so a
single re-rendered element always gets the number matching its current
position, never a stale cached one.

**Renaming an element preserves its numbered filename's prefix.**
`_try_rename_metadata_only` in `gui.py` (the rename-without-re-render
optimization, see "Background render queue" below) used to always
reconstruct the new PNG path as `f"{new_name}.png"`; with numbered
filenames the on-disk name is `f"{number} {name}.png"`; and a *pure* rename
never changes an element's position (only reordering does), so its number
is unchanged. The fix reads the existing filename's stem and swaps only the
name portion (`"204 nord" → "204 north"`), falling back to a full
discard+enqueue re-render if the on-disk name doesn't match either the
plain or `"{prefix} {name}"` shape (defensive — never guesses).

**Known gap: reordering does not auto-renumber existing PNG filenames.**
Dragging an element to a new tree position changes what number
`compute_drawing_numbers` will assign it (and everyone after it in that
kind) on the *next* render, but reordering itself has never triggered any
re-render (`_on_tree_reordered` only rebuilds the canvas/tree and marks the
*project* dirty, not the *render queue* dirty — same as before this
feature). So immediately after a reorder, a Level's freshly-regenerated
label can show a new number while its still-cached PNG filename (and
`sections.json` `filepath`) keeps the old one, until the affected elements
are actually re-rendered (Process all, or edit each one). This mirrors the
pre-existing "reordering doesn't move objects in an already-open FreeCAD
document" caveat elsewhere in this file — same root cause (numbers/positions
are recomputed at render/macro time, not tracked as a live diff), same
mitigation (re-run Process all after a reorder to resync).

**Idempotent Level/Building lookup no longer uses Label matching.** Because
a Level's `Label` can now carry a plan number that shifts across reorders,
`_find_arch` (the old Label-based get-or-create used for Site/Building/Level,
since `Arch.makeSite`/`makeBuilding`/`makeBuildingPart` don't accept a
controllable internal object Name) was replaced by `_find_by_key`, matching
a hidden `C2SKey` custom string property instead — stable regardless of what
the Label displays. Keeping the old Label-matching would have meant every
renumber-triggered relabel silently created a **duplicate** Level, orphaning
whatever the user had traced inside the old one. `_find_by_label` (the old
matching logic, kept as a fallback) adopts a pre-`C2SKey` document's existing
objects in place on first encounter (setting their `C2SKey` then), so
documents built by pre-v0.15.0 macro runs self-heal on the next run instead
of duplicating. `_upsert_site`/`_upsert_building`/`_upsert_level` also now
write metadata onto the Site/Building/Level objects — see "Metadata prefers
existing BIM fields over custom ones" below.

**Metadata prefers existing BIM fields over custom ones (v0.15.0, mapping
corrected in v0.15.1).** `_set_str_props(obj, values)` sets each `values`
entry onto whatever property with that name already exists on `obj`, and
only creates a new `cloud2section`-namespaced custom `App::PropertyString`
when nothing already fits — verified by inspecting a real generated
`.FCStd`'s `Document.xml` (`Arch::Site`/`Arch::Building` carry a full IFC-
mapped property set, not just `Label`/`Description`). Concretely:
- **Site** gets the project **address** on its *native* fields:
  `proj.project_street` → `Site.Address`; `proj.project_town` (e.g. `"8000
  Zürich"`) → split by `_split_postal_city` into `Site.PostalCode` +
  `Site.City` (the leading token is treated as a postal code only if it
  contains a digit — `"Beta town"` must not split into postal code `"Beta"`
  + city `"town"`). No custom Site properties are created for this data.
- **Building** keeps `BuildingName` on its own *native* property (same name,
  so `_set_str_props` finds and reuses it automatically — this was already
  correct by coincidence before v0.15.1's audit). Everything else with no
  Building-level equivalent (`ProjectCode`, `ProjectTitle`, `OwnerName`,
  `OwnerAddress1`, `OwnerAddress2`, `PlanType`, `DrawnBy`, `DrawnDate`)
  becomes a custom property, same as v0.15.0. `ProjectStreet`/`ProjectTown`
  were custom Building properties in v0.15.0 — **removed** in v0.15.1 now
  that the same data lives on Site's native fields instead, avoiding two
  divergent copies.
- All of this is still **write-only decoration, not a data source**: the
  title block's `EditableTexts` are computed straight from `proj`/the
  element's own name in Python at macro-generation time, exactly as before —
  never read back from these BIM object properties. Renaming a Level's Label
  or editing Site's Address by hand inside FreeCAD does **not** propagate
  back into cloud2section or the title block; cloud2section (edit there,
  then re-run the macro) remains the single source of truth — a deliberate
  choice over FreeCAD-native expression binding, which would have made the
  title block genuinely fragile across FreeCAD versions.

## Building label uses the project code (v0.15.0)

The Arch **Building** object's `Label` (FreeCAD model-tree display) is
`proj.project_code` when set, falling back to the existing `layout.project`
(the `proj.name`-derived string) when it's blank — so an untouched project
keeps its current Building label unchanged. `project_code` (3 letters,
uppercased in the GUI's Title Block dialog — `TitleBlockDialog`, not
enforced at the TOML/CLI layer) is meant purely to keep the FreeCAD tree
label short; it is not used anywhere in exported filenames.

## Datum objects merged into one per element (v0.15.0)

Each plan/facade/section's Datum A and Datum B — previously two separate
`Part::Feature` objects (`<name> Datum A`, `<name> Datum B`) — are now ONE
object, `<name> Datum`, via `_upsert_datum_pair`: a single `Part::Feature`
whose `Shape` is a `Part.Compound` of **both** crosses (4 lines + 2 vertices
total), saving one row per element in the FreeCAD tree. Both centre vertices
remain independently snappable — required by the documented "Move Datum A →
Rotate around Datum B" plan-to-section alignment workflow and the `|A-B|`
separation invariant, both unchanged. `layout.py`'s `ElementLayout.datum_a`/
`datum_b` dataclass fields are **unchanged**; only the FreeCAD-macro emission
collapses them — DXF/IFC exporters still consume the two points separately.
**Migration note**: re-running the new macro against a `.FCStd` built by an
older macro version creates the new `<name> Datum` object but leaves the old
`<name> Datum A`/`<name> Datum B` pair orphaned (stable-name lookup has no
way to know they're superseded) — delete the old pair once, by hand, after
upgrading.

## Background render queue (v0.10.0)

A few seconds after a facade/section/plan is drawn or edited, its PNG is
re-rendered in the background so images are (mostly) ready at export time.

- **Enqueue**: every section-level change site calls `_bg_enqueue(name)` —
  `_on_facade_drawn`, `_on_plan_drawn`, `_canvas_geom_changed`,
  `_canvas_plan_changed`, `_on_props_changed` (discards the pre-rename name),
  `_reverse_facade_direction`, `_rename_item` (old name discarded);
  `_delete_selected_items` only discards. Identity = the unique item `name`
  (validated against state again at batch start). `_mark_dirty` itself is NOT
  hooked (it also fires for cloud/project edits and undo restores); undo/redo
  is an accepted gap — the export staleness check still catches missing names.
- **Rename is metadata-only when possible (v0.13.1)**: a pure rename doesn't
  need to touch any pixels, but the PNG filename is derived from the element's
  name (`f"{name}.png"`), and `layout.py`'s column positions are a cumulative
  sum over every element's rendered width (`x_cursor`) plus one shared `scale`
  factor derived from every element's size — so a full re-render triggered
  purely by a rename (e.g. one whose cached image was produced by an older app
  version with slightly different rendering behaviour) could come back a
  fraction of a mm different and shift that element's column, every later
  column, and every datum cross project-wide. `_rename_item` now tries
  `_try_rename_metadata_only(sec_type, old_name, new_name)` first: if
  `sections.json` has a valid, existing entry+PNG for `old_name` and
  `new_name` doesn't collide with anything, it renames the PNG on disk and
  patches just the `name`/`filepath` keys of that entry in place — every other
  cached field (`xsize_mm`, `center_mm`, …) stays byte-identical, so the flat
  layout can never see a changed input from a rename. Falls back to the
  original discard+enqueue re-render (unchanged) when there's no project
  saved yet, no `sections.json`, no matching/valid cached entry, a name
  collision, or a background batch already in flight for either name.
- **On-load staleness check (v0.12.0)**: `_load_file` ends by enqueueing every
  name in `_stale_export_names()`, so a freshly opened project converges to
  fully rendered without a manual Process run. Staleness now also compares
  **geometry** (`_geometry_matches`: state `p1`/`p2` vs sections.json
  `p1_xy`/`p2_xy` for verticals, `z_bottom`/`z_top` for plans, 1e-6
  tolerance), catching TOMLs edited outside the app and the undo/redo gap on
  the next load — not just missing names/PNG files.
- **Debounce + batch**: `_bg_timer` (single-shot, 3000 ms, mirrors the undo
  `_commit_timer`) fires `_bg_maybe_start`, which batches ALL dirty names into
  one background `run <shadow> --no-macro --only n1 --only n2 …` QProcess
  (`_bg_spawn`, overridable for tests). While it runs, further edits
  accumulate; on success the next batch starts immediately.
- **Shadow TOML**: the batch renders from `.{stem}.autogen.toml` written next
  to the real TOML (same folder → relative `output_dir`/cloud paths resolve
  identically, PNGs + sections.json land in the real sections/). The user's
  file is only written on explicit save. `--no-macro` (CLI flag on `run`)
  skips `generate_macro`, so no export artifact ever reflects unsaved state.
  The shadow is deleted by `_bg_shutdown()` and gitignored (`.*.autogen.toml`).
- **Guards** (`_bg_maybe_start` skips silently — never a dialog from a timer;
  dirty survives): unsaved project, CloudLoader running, foreground `_proc` or
  `_export_proc` running, batch already running, no clouds / missing cloud
  files, no valid names. Retried on next enqueue / save (`_write_current`
  schedules a deferred `_bg_maybe_start`) / foreground-run completion.
- **Failure**: nonzero exit or FailedToStart moves the inflight names to
  `_bg_failed` (status bar points at the Log; **no auto-retry** — avoids
  render loops) until one of them is edited again.
- **Coexistence**: the UI stays fully live (no `_set_generating`).
  A foreground Process run calls `_bg_cancel(requeue=True)` first (kill +
  requeue inflight, signals disconnected before kill so a deliberate cancel
  never marks names failed); `_on_proc_done(code==0)` clears dirty/failed for
  the names the run covered (all, if no `--only`) and resumes the queue.
  Cloud add/remove/relink cancel+requeue; project close/open/new and
  `closeEvent` call `_bg_shutdown()` (full reset + shadow cleanup).
  **`_run_launch_dirty` snapshot (v0.16.0, race-condition fix):** the UI
  staying live during a foreground run means an edit can land *after* the
  run's images were already computed from a `_save()`'d snapshot but
  *before* `_on_proc_done` fires — e.g. changing a facade's per-cloud point
  size mid-"Process all". The old `_on_proc_done` unconditionally cleared
  every name the run covered from `_bg_dirty`, discarding that edit's own
  re-render request even though the just-finished run never saw it (this
  was the reported bug: "I changed the point size and it did not trigger a
  recalculation… I had to export the macro to force it"). `_run_generate`
  now snapshots `self._run_launch_dirty = set(self._bg_dirty)` right after
  `self._save()` — i.e. exactly what's dirty as of the state that run can
  possibly reflect — and `_on_proc_done` intersects that snapshot with the
  run's own covered names (`only_names` from `self._proc.arguments()`, or
  the whole snapshot if no `--only`) before subtracting from `_bg_dirty`/
  `_bg_failed`. A mid-run edit to a name already in the snapshot still
  correctly clears (the run *did* cover that state); a mid-run edit that
  changes something *not* in the snapshot, or arrives after the snapshot was
  taken, stays dirty and the queue picks it up on the next batch.
- Orphan PNGs from renames/deletes stay on disk (harmless; `_merge_images`
  drops them from sections.json on the next run).
- **Foreground Process also skips the macro (v0.13.0)**: `_run_generate`
  (Process all / Process selected, `Ctrl+R` / `Ctrl+Shift+R`) now always adds
  `--no-macro` too, same as the background batch. The `.FCMacro` is only ever
  (re)written by the explicit **Export → Export FreeCAD Macro** action (or the
  bare CLI `run` without `--no-macro`, for direct CLI users) — Process is
  PNG-only. This decouples "render images" from "touch the macro a FreeCAD
  session might have open", matching the reasoning for dropping the `.FCStd`
  export (see "Exports" above): the macro update is now a single, predictable,
  user-initiated action instead of a side effect of every render.
- **Quit confirmation while rendering (v0.13.0)**: `closeEvent` calls
  `_is_rendering()` (true while `_proc`, `_export_proc`, or the background
  queue has a subprocess actually running) and asks "Quit anyway and interrupt
  it?" before the usual unsaved-changes prompt, so closing the window mid-batch
  is a deliberate choice rather than a silently killed render.

## Per-machine path remap (v0.19.0; extended to the print-page template v0.19.1)

The `.FCMacro` embeds **absolute** paths for element images and (when
`page_template` is set) the print-page title-block SVG, resolved at
generation time (see "Recommended project folder layout" and "Print pages"
above — this is deliberate, the `__file__`-relative approach was tried and
abandoned for Flatpak reasons). That's a problem whenever the baked-in root
no longer matches reality on the machine actually running the macro — the
same project folder reached under a *different* root on a different machine
(e.g. a server share mounted at `/mnt/server/Projects/…` in the office vs.
a Syncthing copy at `/home/user/Projects/…` at home, or an
external-drive copy elsewhere), **or the project folder simply renamed/moved
on the same machine**. Either way the macro fails to find its files
(`[cloud2section] Image not found: …`, or a broken/empty title-block page),
and the only fix used to be re-running `cloud2section run`/`export macro`.

**Fix**: `_upsert_plane` (element images) and `_upsert_page` (the title-block
template) in the generated macro (`freecad_macro.py`) both call
`_resolve_path(path)` before touching disk. If the embedded path exists,
nothing changes. If it doesn't, `_load_path_remap()` reads
`~/.config/cloud2section/path_remap.json` — a **machine-local** file, never
part of the project/TOML/macro — a JSON list of `{"from": "<old prefix>",
"to": "<new prefix>"}` objects, tried **in order**; the first prefix
substitution whose result exists on disk is used. No match (missing file, or
no rule's substitution exists on disk) falls back to the original path
unchanged, so both functions' existing missing-file handling is
byte-identical to before this existed. Rules are cached per macro run
(`_path_remap_rules` global).

```json
[
  {"from": "/mnt/server/Projects", "to": "/home/user/Projects"}
]
```

Because rules are plain prefix substitutions (not just a mount-root swap),
one rule can cover an entire root that's structurally identical on both
machines, while a project whose folder differs by more than the root (e.g. a
locally-tuned copy with a different `cell_size` suffix in its folder name, or
a one-off rename) needs its own longer, more specific `"from"` prefix — put
such overrides **before** the general rule in the list, since the first
substitution that resolves to an existing file wins. A rename/move rule can
be left in `path_remap.json` permanently even after the macro is eventually
regenerated for that project: the freshly baked-in path then already matches
reality, so `_resolve_path`'s first `os.path.isfile` check succeeds and the
rule's substitution branch is never reached — it's inert, not wrong. A
machine that's never had a remap need (e.g. the office server itself, where
the baked-in path is already correct) needs no config file at all — this is
why the file lives outside the project rather than in the TOML: it's a
property of *where a machine's copies of projects live*, not of any one
project, and setting it up once covers every current and future macro on
that machine without ever needing to regenerate one just to fix a path.

Note `_upsert_plane` still returns `None` (skipping that element's image
entirely, leaving whatever object already exists in the document untouched)
when a path is genuinely unresolvable even after remap — a re-run against a
source that's gone missing can't blank out a previously-good `ImagePlane`.

This is otherwise a macro-only concern — the DXF exporter already references
images by a path relative to the DXF file (or by basename for the
per-element split), and the IFC exporter's texture URL is likewise relative;
neither embeds an absolute path, so neither needed this.

### Archiving a saved `.FCStd` (images are embedded, not just referenced)

Once the macro has run and you `Save As` a real `.FCStd` (see "Recommended
project folder layout" above), that document's `Image::ImagePlane.ImageFile`
is a FreeCAD **included/embedded file property** — the referenced PNG's bytes
are copied *into* the `.FCStd` zip container on save, not merely linked by
path. So moving or archiving that `.FCStd` file on its own — without
re-running the macro against it — is safe: reopening it later from an
archive folder still shows every image, even if the original project folder
(clouds, `sections/` PNGs, the `.FCMacro` itself) has since moved, been
renamed, or no longer exists at all. The path-remap mechanism above only
matters if you *re-run the macro* against that (possibly relocated) document
later — which re-resolves every path against the live filesystem again; a
pure "open for reference" never touches that code path.

## Section-line markers on floor plans (v0.20.0; facades excluded and label
## anchor-centred v0.20.2; label re-aligned in line with the tick v0.20.3;
## offset formula data-fit from a real corrected file v0.20.4)

A plan's "To print" group (see "Print pages" above) now also gets, for
**every section** in the project (facades are deliberately excluded — see
below), a 1 m tick mark at each end of that element's real-world P1→P2
pick — not the full line, which would run across the whole plan and clutter
it. When the element's name ends `"... A - A"` style (`_SECTION_LETTER_RE`
in `freecad_macro.py`: a single letter, dash, same letter again, trailing
whitespace ignored — `"Schnitt A - A"` and `"B-B"` both match, `"A - B"` and
a bare `"AA"` don't), that letter is also tagged as a `Draft::Text` object
just beyond each tick's outer end, in line with it. A name with no such
trailing letter still gets its tick marks, just no letter tag —
`_section_letter(name)` is recomputed fresh from the *current* name every
macro run (same "never cached" philosophy as the drawing-number scheme
above), so renaming a section immediately relabels its tag on the next run,
and removing the trailing letter drops the tag entirely.

**Facades don't get markers at all (v0.20.2)** — `_section_marker_lines`
filters on `el.kind == "section"` only (was `("facade", "section")` in
v0.20.0). A facade doesn't "cut through" a plan the way a section does, so
marking one on every floor plan was noise the user didn't want, distinct
from the letter-tag gate above (which is about the *name*, not the *kind*).

**Geometry** (`_section_marker_lines`, host-side — everything is
precomputed to literal mm values, same idiom as every other primitive this
module emits): for pick `P1 -> P2` with unit vector `u_hat`, the P1 tick
runs from `P1` toward `P2` by `_SECTION_TICK_LEN_MM` (1000 mm); the P2 tick
runs from `P2` back toward `P1` by the same length — both stay within the
pick's own span rather than protruding past it. The letter tag sits near
each tick's *outer* end (the true pick point `P1`/`P2`, not the tick's inner
end), offset by two components: `_SECTION_TAG_PERP_MM` (160 mm) toward the
facing side (`perp_hat = -n_hat = (-u_hat[1], u_hat[0])`, the same `-n`
convention documented in "Facade vs section: which side is `w_front`?" above
and drawn by the canvas direction triangle), plus a smaller
`_SECTION_TAG_INWARD_MM` (110 mm, raised from 80 in v0.20.5 — see below)
pull back along the tick toward its *other* end (`+u_hat` at `P1`, `-u_hat`
at `P2`) — so the tag sits a little inside the tick's own span rather than
beyond its outer tip. When `perp_hat`'s X component is negative,
`_SECTION_TAG_HALFWIDTH_MM` (70 mm, new in v0.20.5) is subtracted from the
tag's X too — see the anchor-growth-direction fix below.

**v0.20.0/0.20.2 offset the tag purely perpendicular; v0.20.3 replaced that
with a purely collinear (in-line) offset after visual feedback; both turned
out wrong, and v0.20.4 replaced the guesswork with values fit from a real
example instead.** The user manually corrected an earlier version's
auto-placed tags to their preferred final position directly in FreeCAD, in
a real project's `.FCStd`, then shared that file. Since the tick objects
(named `f"{plan_base}{sec_base}TickP1/P2"`) and the label objects
(`C2SKey` = `f"{plan_base}{sec_base}LabelP1/P2"`) are this module's own,
their exact endpoint/placement values could be read directly out of the
document's `Document.xml` (a `.FCStd` is a zip archive) and diffed: for each
of 3 sections' 2 ends (6 samples total), decomposing `final_placement -
tick_endpoint` into the tick's own `(u_hat, perp_hat)` basis gave a fairly
consistent perpendicular component (~85–305 mm, averaging ~160 mm, same
axis/sign at every sample) plus a smaller, consistently *inward* along-tick
component (~50–180 mm, averaging ~80 mm) — matching neither of the two
previous pure-axis guesses, which is exactly why both looked wrong. This is
a fit to 6 hand-placed (not measured) points, so treat `_SECTION_TAG_PERP_MM`/
`_SECTION_TAG_INWARD_MM` as a good starting point rather than an exact
match — reconstructing the same 3 sections with this formula lands within
roughly 70–180 mm of the user's actual manual placement (at 1:100 that's
under ~2 mm on the printed page, but it is not pixel-identical).

**No Justification override, no vertical anchor compensation (v0.20.4,
reverting a v0.20.2 attempt).** v0.20.2 had tried `obj.Justification =
"Center"` plus dropping the insertion point's Y by half an assumed text
height, reasoning that `Draft::Text`'s default bottom-left anchor was the
root cause of the original misalignment. The real corrected file disproved
part of that theory: none of its (accepted-correct) label objects have a
`Justification` property set at all — whatever `Draft.make_text()`'s
default anchor is on this FreeCAD version, the user's accepted result was
built with it entirely unmodified. So v0.20.4 removes both the
`Justification` assignment and the vertical compensation from `_upsert_text`
— `_SECTION_TAG_PERP_MM`/`_SECTION_TAG_INWARD_MM` above were fit directly
against that same default anchor, so no separate correction is layered on
top of them. `_SECTION_TAG_HEIGHT_MM` (200 mm) is kept only for
`obj.ViewObject.FontSize` (guarded, headless-safe, same pattern as every
other `ViewObject` property this module sets) — a purely cosmetic 3D-view
glyph height, independent of the printed size, which is still governed
entirely by `DrawViewDraft.FontSize` (fixed `8.00`, see below).

**Second round of fitting against visual feedback (v0.20.5): glyph-growth-
direction clearance + a bigger inward pull.** Regenerating the v0.20.4
macro and checking it in FreeCAD surfaced two residual, specific problems
that the 6-point fit above didn't capture (both ends of one section share
the same `perp_hat`, so this is a *per-section*, not per-point, distinction
the earlier averaging couldn't see):
- **A tag whose `perp_hat` points left (negative X) reads as "too close to
  the line," specifically on that side, while the opposite orientation
  looks fine.** Root cause: `Draft::Text` grows its glyph left-to-right from
  the (unmodified, default) insertion point. When `perp_hat` places that
  point to the *left* of the tick, the glyph then grows back *toward* the
  tick, eating into the clearance `_SECTION_TAG_PERP_MM` was meant to
  provide; when `perp_hat` points right, the glyph grows further away and
  the full clearance holds. Fix: `_SECTION_TAG_HALFWIDTH_MM` (70 mm, roughly
  half a single capital letter's advance width at `_SECTION_TAG_HEIGHT_MM`)
  is subtracted from the tag's X *only* when `perp_hat`'s X component is
  negative (`if fx < 0` in `_section_marker_lines`) — confirmed against the
  reported cases: it was the same section's tag at *both* its ends that
  needed this (matching "the same `perp_hat` sign at both ends of one
  section" exactly), while the other reported sections' tags (different
  `perp_hat` sign) needed no such correction at either end.
- **Tags near the top edge of the sheet read as "slightly too high";**
  bottom-edge tags looked correct already. Since both affected tags
  belonged to sections approaching that edge from *opposite* `P1`/`P2`
  ends (one section's `P1` was its top end, another's `P2` was), this isn't
  a `P1`-vs-`P2` asymmetry — it reads as the existing inward-pull magnitude
  (fit as an average across very different per-section values, see above)
  simply under-shooting for these two. `_SECTION_TAG_INWARD_MM` was raised
  from 80 to 110 mm as a modest, low-risk correction (small enough that the
  previously-correct opposite ends only move a further ~30 mm, judged
  unlikely to be perceptible against the ~70-180 mm spread already inherent
  to this fit).

Both fixes are still approximations tuned against a small number of
real-but-noisy data points, not a closed-form derivation — a further round
of visual feedback (or the interactive grid-nudge approach the user
originally offered as an alternative) may still be needed to close the gap
completely.

**Third round (v0.20.6): the same two step sizes applied again.** A further
visual pass named 4 specific remaining nudges, all phrased as "by the same
amount as before": top A needed to move down more; top C needed to move
down *and* left more; the right end of B needed to move left; bottom C
needed to move left more. Both `_SECTION_TAG_INWARD_MM` (110 → 140) and
`_SECTION_TAG_HALFWIDTH_MM` (70 → 140) were incremented by their own
previous step size rather than introducing new constants, since each of the
4 reported nudges maps onto one of the two existing corrections once its
sign is worked out per section:
- **Inward-pull step (110 → 140) covers 3 of the 4** — "top A down", "top C
  down", and "right-B left" all come from the *same* `_SECTION_TAG_INWARD_MM`
  term, just for different sections/ends: `+u_hat` at a `P1` (AA's top) or
  `-u_hat` at a `P2` (CC's top, BB's right) — both forms mean "pull toward
  this end's *other* point", and for these 3 specific ends that pull happens
  to resolve to "down" (AA, CC — their `u_hat` is vertical) or "left" (BB —
  horizontal `u_hat`). Their un-mentioned counterparts (bottom A, left B)
  get the identical-magnitude pull in the opposite sense, same accepted
  trade-off as the v0.20.5 increase.
- **Half-width step (70 → 140) covers the 4th** — "top C" and "bottom C"
  both needing more leftward movement is exactly the "both ends of one
  section share `_SECTION_TAG_HALFWIDTH_MM`" pattern already established in
  v0.20.5 (CC is the only section here with `perp_hat`'s X negative), so
  one constant bump reaches both without touching A or B at all.

**Fourth round (v0.20.7): both step sizes repeated once more.** "Both C
labels left more" and "top A and C down more" were reported again after
regenerating with v0.20.6's `X`/`Y` fix (see above) — `_SECTION_TAG_INWARD_MM`
went 140 → 170 (same +30 step as the v0.20.5 increase) and
`_SECTION_TAG_HALFWIDTH_MM` went 140 → 210 (same +70 step as its v0.20.5
introduction). No new mechanism was needed, just another turn of the same
two knobs identified in the third round.

**Z height**: these objects sit at `_Z_FLAT_MM + _Z_LINE_LIFT_MM`, one notch
above the plan's own opaque image plane — the same reason the shared Z0
Level line needs the lift (`_Z_LINE_LIFT_MM` in "FreeCAD macro" above): unlike
the Band-2 datums/section lines (which live in a totally separate row from
any image), these markers are drawn directly on top of the plan image itself
and would otherwise render hidden underneath it.

**Objects**: `_upsert_line` (already existed) for the two ticks per element,
keyed by internal Name (`f"{plan_base}{sec_base}TickP1/P2"`, unique per
plan+element pair since the same section crosses every floor). The letter
tag is a new primitive, `_upsert_text` (`Draft::Text` via `Draft.make_text` —
`import Draft` was added to the macro header for this), keyed by a new
`C2SKey`-based lookup, `_find_by_key_any` — `Draft.make_text` can't take a
controllable internal object Name any more than `Arch.makeSite`/
`makeBuilding`/`makeBuildingPart` can (see `_find_by_key`'s docstring), so
identity is tracked the same way. `Draft::Text` specifically (not
`App::Annotation` or a generic `Part::Feature`) is required here because
`TechDraw::DrawViewDraft` — the live view already sitting on the "To print"
page — has dedicated, scale-aware support for rendering Draft Text/Dimension
objects as real vector text on the page; that support is exactly what the
new `FontSize` setting below controls.

**`Draft.make_text()`'s placement-point argument name isn't stable across
FreeCAD versions (v0.20.1 fix)** — v0.20.0 called it as
`Draft.make_text([text], point=FreeCAD.Vector(x, y, z))`, which raised
`make_text() got an unexpected keyword argument 'point'` on at least one
real FreeCAD build (the `point`/`placement` kwarg has changed name/shape
across `Draft.py` versions; the exception wasn't a headless-vs-GUI thing,
it fired even in the GUI). Fixed by never passing a placement to
`Draft.make_text()` at all: create with just `Draft.make_text([text])` (text
at the object's default origin) and set `.Placement` ourselves immediately
after — the exact same statement the get-or-create "already exists" branch
below it was already using, so both paths now share one placement
mechanism that only depends on `FreeCAD.Placement`/`FreeCAD.Vector`, never
on `Draft.make_text()`'s own kwarg surface.

All of this is nested straight into that plan's `_toprint` group
(`_nest(_toprint, _upsert_line(...))` / `_nest(_toprint, _upsert_text(...))`)
— the same group the DraftView already sources — so the markers show up on
the printed page automatically, no separate wiring needed. Emitted only
when `page_template` is set **and** that specific plan has
`include_layout=True` (same gate as the rest of the "To print" content); the
section side has no independent gate — a section without its own print page
still contributes tick marks (and its letter, if any) to every plan, since
the marks describe where its cut crosses the plan, not whether that cut has
its own drawing.

## DraftView print formatting: line width by scale, fixed font size (v0.20.0)

`_upsert_draft_view` now also sets two `TechDraw::DrawViewDraft` properties
that control how its (live) "To print" content is actually rendered on
paper, independent of how thick/large that content's own FreeCAD view
properties say it is in the 3D view:

- **`LineWidth`** — `0.05` mm at `"1:100"`, `0.1` mm at `"1:50"`
  (`_DRAFT_LINE_WIDTH_BY_SCALE` in `freecad_macro.py`, falling back to the
  `"1:100"` value for anything unrecognised) — coarser at the larger 1:50
  scale so lines don't read as too thin once actually plotted at that size.
- **`FontSize`** — a fixed `8.00` regardless of scale — this is what
  actually renders the new section-letter tags above (and any Draft
  dimensions the user adds by hand) at a legible, consistent size on the
  page.

Both are set in their **own** `try/except`, deliberately separate from the
existing `Source`/`Scale`/`X`/`page.addView()` try block above them — so a
property glitch here can never again skip that essential wiring, which is
exactly the failure mode the `Source`-as-a-list bug (documented in this
function's own docstring, v0.15.0→v0.15.1) already warns about once.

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
2b. **Auto cell size** (`_auto_cell_size`, when `auto_cell=True` — the CLI sets it
    for every surface render): coarsen `cell_size` to the in-slab density so each
    pixel holds ~2 points, clamped to `[project cell_size, 0.10 m]`. Returned to
    the caller as a 6th value so the cut overlay + metadata use the same grid.
3. Compute pixel indices `(row, col)` (same grid as xray)
4. **Single-pass sort-based rasterize** (`_rasterize_depth_rgb`, rewritten
   v0.18.0): `flat_idx = row*n_cols + col`, then
   `order = np.lexsort((-w_f, flat_idx))` groups points by pixel with the
   frontmost (highest w) point first in each group, and a boolean
   adjacent-diff picks out each group's first entry in one vectorised pass —
   giving both `pix_depth` (max w) and `pix_rgb` (frontmost colour, or
   mid-grey if the cloud has no RGB) without the old two-pass
   `np.maximum.at` + winner-mask re-scan (see "Why surface-mode facades used
   to render slower" below for why this was worth doing).
5. **Dilation** (`_dilate_points`, called `_depth_aware_splat` before
   v0.18.0): give each filled pixel a `point_size`² (or disk, above
   `_CIRCLE_THRESHOLD`) footprint, **depth-aware** — a target pixel is
   overwritten only when the growing point's w is greater than what already
   occupies it, so a far point can never smear over a nearer surface (this
   was briefly removed in v0.18.0 and restored in v0.18.2 after a real
   regression — see "Why surface-mode facades render slower" below). The
   cross-cloud merge in the per-cloud-override path is separately
   depth-aware too (whichever *cloud* is frontmost per pixel wins).
6. Compose white where still empty (no interior hole-fill, removed v0.18.0 —
   a coverage gap now stays a visible pinhole), `np.flipud`, return 24-bit
   RGB (`mode="RGB"`)

**Why surface-mode facades used to render slower than xray plans (resolved
v0.18.0).** Investigated in v0.17.0 first: there was never a distance-from-
camera estimate or first-chunk/first-slice heuristic to strip out — the old
depth buffer already evaluated *every* in-slab point to find each pixel's
frontmost winner, and even before facades became fully unbounded (v0.18.0,
see "Facade slab model" above) a facade's slab already spanned nearly the
whole building depth by default, so surface mode was never looking at a
"first slice" to begin with. The real cost was structural, confirmed
empirically on a real 222M-point project facade: 57s at 5mm/px cell_size vs.
7m12s at 2mm/px — worse than the 6.25x pixel-count ratio alone predicts,
because CPU utilization collapsed from 304% to 119% under memory pressure
from the flood-fill/splat buffers (211M minor page faults vs 22M at 5mm).
Two structural costs were identified and removed in v0.18.0:
- The old `_rasterize_depth_rgb` made **two** chunked passes over every
  point (one `np.maximum.at` pass for the depth buffer, one more to
  re-derive the winner mask and copy colour) where `generate_xray`'s voxel
  accumulation made one; `np.maximum.at` is also an unbuffered
  scatter-reduce, markedly slower per element than a vectorised sort.
  **Fixed**: replaced with the single-pass sort-based rasterize (step 4
  above).
- The old `_fill_interior_holes`'s exterior flood-fill was an iterative
  border-BFS over the **whole pixel grid**, up to `n_rows + n_cols`
  Python-level iterations each doing several full-array shift+OR passes
  (and allocating full-grid temporaries every iteration) — cost scaled with
  total pixel count (`1/cell_size²`), not point count, and xray had no
  equivalent step at all. **Fixed**: removed entirely, no replacement (step
  6 above) — the accepted product tradeoff is that a coverage gap now
  renders as a visible pinhole instead of being automatically closed.
The Cell size dropdown (GUI Clouds panel, v0.17.0) remains a direct,
independent lever for pixel-count-bound costs (coarser `cell_size` → fewer
pixels) on top of these structural fixes.

**v0.18.0 also (mistakenly) dropped depth-awareness from step 5's point
growth, reverted in v0.18.2** — see "Point size" above and `_dilate_points`'s
own docstring for the full incident; unlike the two structural fixes above,
this was a genuine regression (facades reading as see-through into interior
rooms), not an accepted tradeoff, and the fix is a pure revert of that one
piece with no new cost — the sort-based rasterize and hole-fill removal
both stayed.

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
    Left: sidebar `side_split` — QSplitter(Vertical, min 320 px, children not
    collapsible) — three independently resizable, bordered QGroupBox blocks,
    each user-draggable against its neighbours (v0.9.2 restructure; previously
    a single fixed QVBoxLayout with hardcoded stretch factors; moved from the
    RIGHT side to the LEFT in v0.9.6 — with the tab bar at the bottom of the
    canvas, the sidebar blocks' bottom edges no longer visually compete with
    the tab bar, which killed the recurring "step"/misaligned-corner reports):
      QGroupBox "Clouds"     — cloud rows + [Add point cloud] + [Generate preview]
      QGroupBox "Sections"   — context buttons ABOVE the tree (was below, at the
                               panel's very bottom, before this restructure):
                               [+Plan][-]  or  [+Facade][+Section][-], then
                               QTreeWidget (roots Plans, Facades, Sections — no
                               longer bold, see _build_tree_roots)
      QGroupBox "Parameters" — QScrollArea(_AutoStackedWidget — props forms),
                               scrollbar only appears if the block is resized
                               smaller than the current form's content
    Right: QTabWidget (tabs at bottom, South position)
      Tab 0 "Plans":              SideViewCanvas (XZ elevation X-ray)  ← default, leftmost
      Tab 1 "Facades & Sections": TopViewCanvas (XY top-down X-ray)
  StatusBar
```

Sidebar stretch factors are back to even Sections/Parameters shares
(`0` Clouds / `1` / `1`, `setSizes([160, 340, 340])`): the v0.9.5 rebalance
(`3`/`1`, `[160, 380, 340]`) only existed to shrink Parameters dead space that
read as a bottom-edge misalignment against the tab bar — moot now that the
sidebar is on the left — and was reverted in v0.9.6.

### Menus

- **File**: New project / Open project / Save / Save As / Close Project / Open Cloud
  (Ctrl+Shift+O) / **Title block info…** (v0.14.1) / Quit. Close Project
  (`_close_project`) prompts to save unsaved changes (`_prompt_save_if_dirty`),
  then resets to the empty default state and clears both canvas preview images
  (`_CloudCanvas.clear_image`) — same reset path as opening a different
  project, just with no project loaded afterward. Title block info opens
  `TitleBlockDialog` — see "Print pages" above.
- **Edit**: Undo (Ctrl+Z) / Redo (Ctrl+Shift+Z)
- **Process**: Process all (Ctrl+R) / Process selected (Ctrl+Shift+R) / Regenerate
  Preview (`_regen_act`, enabled when a cloud is linked). "Process …" runs the CLI
  to render section PNGs (`--no-macro` — see "Background render queue" above);
  "Regenerate Preview" only rebuilds the GUI top/side preview — named distinctly
  to avoid confusion. The right-panel cloud label is shown in **black** with a
  separator bar beneath it; there is no longer an in-panel Regenerate button.
- **Export** (v0.10.0): Export DXF… / Export IFC… / Export FreeCAD
  Macro — see "Exports: layout.py + DXF + IFC + macro" above for the full flow
  (staleness check, render-first chaining, overwrite confirmation, dedicated
  `_export_proc`).
- **Window**: Show Log (Ctrl+L) / Project Information / About cloud2section.
  Project Information (`ProjectInfoDialog`, v0.13.10) is a small, non-modal,
  read-only summary — **file name** (relabeled from "Project name" in
  v0.14.1, since the print-facing title now lives in its own field — see
  below), TOML path, output folder, project-default cell size and render
  mode, facade/section/plan counts, and the cloud list (name + stored path)
  — refreshed from current state every time it's opened (`_show_project_info`),
  so it can be left open while editing. Added because the title bar (below)
  no longer shows the project path at all.

### Window title (v0.13.10)

The title bar is **always exactly `"cloud2section"`** — `_update_title()`
used to append the project name, full TOML path, and a `*` dirty marker, but
this made the title bar grow to the width of a long absolute path and
duplicated information now better placed in Window > Project Information (the
project path, plus everything else, on demand) rather than always-on in a
window chrome that's often truncated by the OS anyway. All existing
`_update_title()` call sites are unchanged (still called after every relevant
state mutation) — the method itself was simplified to a no-op-looking
constant `setWindowTitle` rather than removing the calls, since a future
per-project decoration is one small change away if ever wanted.

### Undo/redo (v0.4.1)

Snapshot-based on `self._state` (deep copies). Every mutation funnels through
`_mark_dirty()`, which restarts a 500 ms settle timer (`_commit_timer`); when it
fires, `_commit_undo_state()` pushes the previous `_committed_state` if the state
changed — so a burst of edits (typing, dragging) collapses into one undo step.
`_undo`/`_redo` swap between undo/redo stacks and call `_apply_state()` (rebuilds
canvas + tree). `_restoring` guards against re-entrant snapshots. History resets
on open/new (`_reset_undo`). Stack capped at 50.

### Props panel formatting (v0.4.1; label alignment reworked v0.9.2)

`_PropsBase` gives every row a fixed-width **left**-aligned label (`_mk_label`)
and `_std_field()` makes inputs expand uniformly, so all fields align on both
sides across the main form and the Overrides group. The fixed width itself is
no longer computed per props-widget instance — `_finalize_labels_shared`
(called once from `_build_ui`, after all three props widgets exist) takes the
widest label text across **all** of facade/section/plan props and applies that
one width everywhere, so switching between the Facades & Sections tab's two
pages (or to Plans) never shifts where input fields start — previously each
widget's own `_finalize_labels()` sized its column independently, so e.g. plan
props (shorter labels) had its fields start further left than section props
("Depth in front:" is the longest label project-wide). Spin boxes show 2
decimals (`_SPIN_DECIMALS`) except pixel size (`cell_size`, 3 dp so 0.005
works). `QLocale.setDefault(QLocale.c())` forces "." as the decimal separator
regardless of system locale. Override spins have an inline "X" clear button
(`_add_clear_button`) that resets them to blank (= project default).

`_AutoStackedWidget` (replaces a plain `QStackedWidget` for `_props_stack`)
overrides `sizeHint`/`minimumSizeHint` to defer to `currentWidget()` instead of
Qt's default (the max size hint over every page ever added) — otherwise a
shorter page (facade/plan props) sat inside a QScrollArea sized for the
tallest page (section props, more override fields) and showed dead space below
its own content even at the panel's natural size, independent of how large the
user had resized the Parameters block.

The per-section override fields **"Slab depth"**, **"Depth layers"** and
**"Pixel size"** were removed from the props forms. Legacy `slab_depth` migrates
into the `w_back` field on `load()` (explicit `w_back` wins); `get_state()`
returns `slab_depth=None`, `cell_size=None` and `n_voxel_layers=None` so those
keys are dropped from per-section overrides on the next save. The TOML keys still
exist (project-level defaults, CLI, back-compat loader) — only the per-section UI
controls are gone. `n_voxel_layers` always uses the project default (64). For
**xray** renders `cell_size` is the project default (0.005); for **surface**
renders the CLI passes `auto_cell=True`, so `cell_size` is auto-coarsened to the
in-slab point density (`_auto_cell_size`, clamped to `[project cell_size, 0.10]`)
— this is why there is no per-section "Pixel size" control: a sparse
photogrammetry roof picks its own coarse pixel automatically, a dense facade
stays at the project default. The effective value is logged (`… @ N mm/px`) and
stored in `sections.json`.

Override fields differ by type (`FacadePropsWidget` branches on `sec_type`):
- **Facades**: Render mode only (they render with the default depth slab — 1 m
  front / full depth behind — so no depth controls are shown).
- **Sections**: Depth in front (`w_front`), Depth behind (`w_back`), Render mode,
  and **Point size cut** (`cut_point_size`) — the pixel width of the bold black
  cut line (points within `cut_half_width` of the cut plane); blank = default 1,
  **explicit `0` disables the cut-line overlay entirely** (skipped in
  `cli._process_vertical`: `if apply_cut_overlay and cut_point_size > 0`). `0` is
  a real, enterable value here, not the blank sentinel — see `_OptSpinInt` below.
  Threaded through `project.SectionDef.cut_point_size` → `cli._process_vertical`
  → `overlay_section_cut(point_size=…)`. See "Facade vs section: which side is
  `w_front`?" above for what "front"/"behind" mean for sections.

**All three types (Facades, Sections, Plans) show an "Include layout"
checkbox** (v0.15.0, `QCheckBox`, in the overrides group), default
unchecked — TOML: `include_layout`. This is the per-element opt-in that
gates a TechDraw print page (see "Per-element opt-in and plan numbering"
above); unrelated to render mode/depth and shown regardless of it.

Neither type shows a **uniform Point size** field any more — every cloud
renders at the default splat size (`_DEFAULT_SURFACE_POINT_SIZE`, 2 px as of
v0.16.0) unless overridden. What both types *do* show, in the
"Render from" group **while render mode is surface**, is a **per-cloud**
point-size spin (`_CloudRenderRow`, see "Per-cloud manual point-size override"
above) — a manual nudge for one specific cloud that renders too sparse in that
facade/section/plan, distinct from the removed project-wide scalar. The column
is hidden for xray elements (point size is a surface-splat concept and has no
effect there).

**Render mode combo has no blank row (v0.13.6).** `_ReqCombo` (replaced
`_OptCombo`, which had an empty first row meaning "project default" — it read
as a broken/empty entry) lists only `xray`/`surface`, so the combo always
shows the mode that will actually render. Loading an item whose TOML has no
explicit `render_mode` displays the project-level default
(`MainWindow._load_props` passes it as `load()`'s `render_default`), and
`get_state()` returns the shown text, so the mode becomes explicit in the TOML
on that element's next edit/save — same effective render either way.

Field labels carry **no parenthetical unit**; the unit is shown as a live suffix
inside the field instead (`_OptSpin`/`_OptSpinInt`/`QDoubleSpinBox` `setSuffix`):
metres show e.g. `1.00 m`, pixel counts `3 px`.

**Grey default-value placeholder.** While an override field is blank (no
explicit value) and doesn't have focus, it displays the *effective* default —
e.g. `2.00 m`, `0.00 m`, `1 px` — in grey via a swapped `QPalette`
(`_OptBlankMixin._ghost_palette`), so the value that will actually be used is
visible without you having to remember it. It's display-only, never a
real/selectable value: clicking into the field blanks it to a plain empty box
ready for typing (`focusInEvent`); leaving it without typing anything restores
the grey default (`focusOutEvent`). Typing a real value, or clearing an
existing one back to blank (the "✕" button or emptying the text), both go
through the same `_refresh_display()` so the visual state can never drift from
`_blank`. (Focused-but-blank shows a single space, not an empty
`specialValueText` — Qt falls through to painting the raw sentinel number, e.g.
`-99999.00`, when `specialValueText` is `""`.) `set_default_hint(text, value=…)`
takes both the display string and the raw number (used by `stepBy` below);
callers that only need the text can omit `value`.

**Arrow keys/spin buttons on a blank field step from the shown default, not the
sentinel.** `_OptBlankMixin.stepBy` seeds the real value to `_default_value`
(passed to `set_default_hint`) before calling the base implementation, when
currently blank — otherwise pressing the down arrow on a field showing e.g.
grey `1 px` was a no-op (already at `minimum()`), instead of the expected
"start from 1 and go down".

**`_OptSpinInt`'s blank sentinel is `minimum - 1`, not a hardcoded `0`** —
`_OptSpinInt(suffix, minimum=1)` so `minimum` itself is always a legitimate,
enterable value. Point size fields keep the old default (`minimum=1` →
sentinel `0`, unchanged). `cutsize_spin` is constructed with `minimum=0` (→
sentinel `-1`) specifically so a user can type literal `0` to disable the cut
overlay, distinct from leaving the field blank (→ default 1).

`PlanPropsWidget` connects **`render_combo`** to `changed` — it was previously
unconnected, so a plan's render-mode change never
marked the project dirty and was lost on save (facade/section forms always had
these connections).

**Clouds panel** (`_rebuild_cloud_panel`): one row per cloud — bold name + point
count in millions (`_point_count_label`, header-only read via `cli._cloud_point_count`,
cached in `self._point_count_cache`) + a "⚙" **re-link** button + a "−" remove
button. Below: an **Add point cloud** button (`_open_cloud_file`) and a **Generate
preview** button (`_regenerate_preview`, enabled only when ≥1 cloud). Adding a
cloud no longer renders the preview — that happens only on the Generate-preview
button (or the Process ▸ Regenerate Preview action). There is no longer a status
label under the title; loading/preview/error status goes to the status bar. The old
`_set_cloud_label` / `_cloud_lbl` and the `_CLOUD_*_STYLE` constants are gone.

**Cell size dropdown (v0.17.0).** Below the cloud rows, a "Cell size:" combo
(`self._cell_size_combo`, `CELL_SIZE_OPTIONS_MM = (2, 3, 4, 5)` in `project.py`)
edits the project-wide `cell_size` (pixel size in metres) that used to be
TOML-only — the same field every render's `_compute_grid_bounds` uses, and
the base/minimum a surface render's `_auto_cell_size` coarsens from. This is
a resolution/speed/weight trade-off control: a coarser cell size means fewer
pixels per image, which speeds up every render (xray's voxel accumulation and
surface's `_dilate_points` both do per-pixel work that scales with grid size)
and produces smaller PNGs and lighter FreeCAD image-plane decode footprints
(see the CAD decode-budget notes under "Exports" — a coarser render is less
likely to ever need the `_fcview.png`/`_dxfview.png` downsampled sidecar in
the first place). Surface mode's *point*-bound costs (`_project_filter`,
`_rasterize_depth_rgb`'s sort) don't shrink with cell_size — see "Why
surface-mode facades used to render slower" above.

`_refresh_cell_size_combo()` (called at the end of `_rebuild_cloud_panel`,
so it covers every load/new/undo-restore path that already refreshes the
cloud list) displays the **closest** of the 4 presets to the stored value
under a `blockSignals` guard, so merely opening a project with a legacy or
hand-edited non-preset `cell_size` never silently rewrites it — only an
actual user selection does. `_on_cell_size_changed` writes the new value (a
no-op if it's unchanged from the current one) and — because a resolution
change invalidates literally every already-rendered PNG, not just the
elements a normal edit would touch — calls `_bg_enqueue` for every name from
`_element_names()`, the same "enqueue everything" treatment used nowhere
else in the codebase (every other `_bg_enqueue` call site enqueues just the
one element that changed). This makes the workflow "change cell size →
Process all → re-export the macro" converge every image to the new
resolution; the background queue picks the same names up on its own if the
user doesn't run Process all explicitly. Re-running the macro afterward
syncs an already-open FreeCAD document for free: `_upsert_plane` (the
macro's per-Level image upsert) already updates `ImageFile`/`XSize`/`YSize`
on the **existing** `Image::ImagePlane` object rather than creating a new
one, so a smaller/coarser PNG swaps in place — no manual FreeCAD-side
cleanup needed for a resolution downgrade (e.g. desktop → laptop mid-project).

**Re-linking a missing cloud.** Paths are resolved by `_resolve_cloud_path`
(TOML-relative → absolute); `_missing_clouds()` returns the cloud entries whose
file is absent. A missing cloud's row is shown in red ("missing" instead of a
count). The ⚙ button calls `_relink_cloud_dialog` → `_relink_cloud(name)`, which
opens a file picker (starting at the old folder if it exists) and repoints that
cloud's `path` **without changing its name**, dropping the stale point-count cache
entry and re-storing the path relative to the TOML when possible. `_relink_cloud`
does not save/rebuild itself so it can be batched. Before any cloud read —
`_regenerate_preview` (preview) and `_run_generate` (image generation) —
`_ensure_clouds_present()` runs: if any cloud is missing it asks the user whether
to re-link, then opens a picker for each missing cloud **one after another**;
returns False (aborting the operation) if the user declines or any remain missing.

**Portable cloud paths (v0.9.0).** All cloud paths are stored **relative to the
TOML folder** via `_store_cloud_path` (`os.path.relpath`, so it emits `../…`
segments for clouds living outside the project subfolder — the real layout keeps
clouds in a sibling of the `Cloud2SectionFolder`, e.g.
`ProjectFolder/LidarAndDrawings/cloud/scan.laz` while the TOML sits under
`…/LidarAndDrawings/Cloud2SectionFolder/`). This keeps a project portable: the
same ProjectFolder synced to a different absolute root (NAS vs Syncthing on the
laptop) still resolves its clouds as long as the internal structure is unchanged.
Previously a cloud outside the TOML folder fell back to an **absolute** path and
was lost on the other machine. `_store_cloud_path` is used by `_open_cloud_file`,
`_relink_cloud` and `_save_as`; it falls back to an absolute path only when there
is no TOML yet or no relative path exists (different Windows drive). The CLI loader
(`project.load_project`) already resolves with `(base / raw_path).resolve()`, which
handles the `..` segments.

**Save As** (`_save_as`, File menu, `Ctrl+Shift+S`) saves to a new location and
**re-relativises** every cloud path (resolve against the old TOML folder, re-store
relative to the new one) so the clouds keep pointing at the same files. `_save` and
`_save_as` share `_write_current()`.

**Drag-and-drop open.** The main window has `setAcceptDrops(True)`; dropping a
local `.toml` file anywhere on the window opens it (`dragEnterEvent`/`dropEvent` →
`_dropped_toml` → `_prompt_save_if_dirty` + `_load_file`). The dirty-state prompt
was factored out of `_open_project` into `_prompt_save_if_dirty()`.

**Window geometry** is persisted via `QSettings` key `window_geometry`
(`saveGeometry` in `closeEvent`, `restoreGeometry` in `__init__` after
`_build_ui`); falls back to the 1400×860 default on first run.

### Canvas items

**`FacadeItem`** (in `TopViewCanvas`):
- `sec_type="facade"`: line only (thick) + direction triangle + P1/P2 handles
- `sec_type="section"`: rectangle with fill + all 4 handles (P1, P2, front, back)
- Body drag (click+drag on item body, NOT a handle) translates P1+P2 together
- Direction triangle (orange, z=12): click reverses P1/P2 → flips n_hat
- Canvas normal (`FacadeItem._uvn`) = `u_hat × ẑ` = `(uy, -ux)` — the SAME
  outward/camera side (+w) the CLI renders (matches
  `geometry.define_vertical_plane`). The front/back rectangle and both depth
  handles are positioned from this `n` and always match what the CLI actually
  renders; only the drawn triangle icon (see next bullet) rotates the other way.
  Before v0.9.1 the canvas used the CCW normal for everything (rectangle
  included), so the whole display was mirrored relative to the rendered slab —
  since fixed, `n` itself must never be flipped again or that regression returns.
- The triangle icon itself is drawn pointing at **`-n`** (opposite of the `n`
  above) — i.e. into the cut/viewing direction, not the CLI's outward +w side.
  This is a pure display rotation local to `_rebuild()`'s direction-triangle
  block: it has no effect on `_corners_scene()`, the front/back handles, or
  `on_reverse` (still a plain P1/P2 swap), so flipping it can never desync the
  arrow from what actually renders. (v0.9.1 briefly drew the triangle at `+n`
  with a persistent "OUT" text tag next to it; users found the arrow's meaning
  unintuitive — for a freehand-drawn line there's no fixed "outside" the arrow
  can reliably indicate, since direction is just whatever way you dragged — so
  both were replaced with this simpler "points into the cut" convention and no
  tag.)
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
- Pressing **Delete** with one or more sections selected calls `_delete_selected_items()`
  (same as the "−" button), which shows a confirmation dialog before removing them.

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

`_run_generate()` spawns the CLI as `sys.executable -m cloud2section run <toml>`
via `QProcess`. A `cloud2section/__main__.py` makes `-m` work. **Do not** use
`Path(sys.executable).parent / "cloud2section"` — that guesses the console-script
location and is wrong in the Flatpak (`sys.executable` is `/usr/bin/python`, but
the script is at `/app/bin/cloud2section`), so the process failed to start. A
failed start emits `errorOccurred(FailedToStart)` but **not** `finished()`, which
silently hung the modal progress dialog forever. `errorOccurred` is now connected
(`_on_proc_error`) and handles `FailedToStart` so a launch failure can never hang.

### FCMacro naming fix

`_save()` sets `project["name"] = toml_path.stem` if name is empty, preventing the
macro from being written as `.FCMacro` (hidden file).

### Preview cache (top/side X-ray)

The top/side X-ray previews are cached in the project's **sections folder**
(`output_dir`) so reopening a project never re-reads the multi-GB clouds. The
preview renders **all clouds merged** (xray; `CloudLoader` takes a list of paths
and concatenates the xyz):

- `preview_top.png`, `preview_side.png` — the rendered greyscale previews
- `preview_meta.json` — `clouds` (ordered list of cloud paths) + `top_bounds`/
  `side_bounds` (so the `WorldTransform` can be rebuilt on load)

Helpers on `MainWindow`: `_output_dir()`, `_preview_cache_paths()`,
`_cloud_paths()`/`_cloud_key()`, `_save_preview_cache()`, `_load_preview_cache()`.
The cache is keyed to the **ordered cloud-path list**, compared as **files
resolved against the TOML folder** (`_same_cloud_files`), not as raw strings —
so the same project opened from a different sync root (NAS mount vs Syncthing
copy) or a path that migrated absolute → relative keeps its cache. If the
resolved set or order changed (or a legacy `las_file`-keyed cache no longer
matches), `_load_preview_cache()` returns False and the user is prompted to
Regenerate (stale cache is never shown).

Flows:
- **Add Cloud / first cloud** — `_open_cloud_file()` calls
  `_ensure_saved_location()` to prompt for the TOML location *before* rendering,
  appends the cloud to `state["clouds"]`, saves, then `_start_cloud_load()`
  renders the merged preview and `_on_load_ready()` writes the cache. Removing a
  cloud (`_remove_cloud`) scrubs it from every section's `clouds` selection.
- **Open Project** — `_load_file()` loads the cached preview (no cloud read). If
  there's no cache it shows "no preview — click Regenerate" rather than
  auto-loading the cloud; if the cloud is missing it warns.
- **Regenerate preview** button (under the cloud-name label in the right panel,
  `_regenerate_preview()`) re-reads the cloud, rebuilds the preview, and
  re-caches it. Enabled whenever a cloud is linked.

**Preview loading is non-modal (v0.13.10).** `_start_cloud_load` used to show
`ProgressDialog` with `setModal(True)`, freezing the entire window (tree,
canvas, props, menus) for the full multi-GB cloud read — unlike every other
long-running operation in the app (the background render queue never blocks
at all; see "Background render queue" below). The dialog is now shown with
`setModal(False)` for this path specifically, so drawing/editing/the tree stay
usable while a preview loads in its `CloudLoader` `QThread`; progress still
updates the same dialog and the status bar. `_run_generate` (Process
all/selected) explicitly re-asserts `setModal(True)` before its own `.show()`,
since the two flows share one `ProgressDialog` instance — Process is
unaffected and still blocks via `_set_generating(True)`, same as before.
`_start_cloud_load` now also guards against a second overlapping load (a
plain status-bar message, no dialog) — previously the modal dialog made this
impossible by construction; removing the modal made it newly reachable (e.g.
a fast double-click).

### Draw-preview lifetime (crash fix)

The interactive draw preview (`_CloudCanvas._update_draw_preview` in the two
canvas subclasses) reuses a **single** persistent `QGraphicsItem` updated via
`setLine()`/`setRect()` per mouse-move, instead of remove+add churn. The old
churn freed items still referenced by a pending `paintEvent`, causing a
use-after-free segfault while drawing on a large/slow scene. `mouseReleaseEvent`
tears the preview down (`_clear_draw_preview()`) *before* `_finish_draw()` emits
its `*_draw_requested` signal, so no removed item lingers during the reentrant
scene update.

## Packaging

Distribution is via **Flatpak** — `packaging/flatpak/`. App ID
`com.scanarc.Cloud2Section`. `build-flatpak.sh` builds against the
`org.freedesktop.Platform//24.08` runtime (Python 3.12) and emits a single
`cloud2section-<version>.flatpak` bundle that installs on any distro. Deps are
pip-installed from PyPI manylinux wheels at build time (`--share=network` build
arg; no runtime network). Sandbox uses `--filesystem=host` because the generated
`.FCMacro` embeds absolute image paths and the app reads/writes clouds anywhere.
(The `--talk-name=org.freedesktop.Flatpak` permission for driving the host's
`freecadcmd` was removed in v0.13.0 along with the `.FCStd` export — see
"Exports" above.) GUI is the `command` (`cloud2section-ui`); CLI via
`flatpak run --command=cloud2section …`. The desktop/icon/metainfo basenames must
equal the app ID. `build-flatpak.sh` reads the version from `__init__.py`.

For local dev use an editable venv install (`pip install -e ".[gui]"`); the old
`packaging/install.sh` was removed in favour of the Flatpak.

## Versioning

`__version__` is set in `cloud2section/__init__.py`.
Current: **0.20.7** (pyproject.toml carries the same version — keep in sync)

## Image margin (v0.4.0)

Images get a proportional margin of **10%** of each axis extent on every side
(`_MARGIN_FRAC` in `projection.py`, applied in `_compute_grid_bounds`). The
project-level `padding` (metres) is now an *extra* absolute margin on top of that
and defaults to `0.0`. Shared helpers `_compute_grid_bounds()` /
`_project_to_pixels()` are used by both `generate_xray()` and `generate_surface()`.

## Generation concurrency & memory (v0.5.0)

`cloud2section run` defaults to **sequential** (`--jobs 1`) — one image at a time.
The cloud is loaded **once** and shared, but each section's projection allocates
several GB of *transient* per-section arrays (u/v/w, voxel indices). Running N
sections at once multiplies that working set, which OOM-killed large clouds
(225M points → ~15 GB/section × 4 workers ≫ RAM). Sequential bounds memory to one
section's working set.

**GUI "Process all" uses `--jobs 0` (auto, see below); "Process selected" and
the background queue stay sequential (v0.13.7).** `_generate_all` (Process all,
`Ctrl+R`) passes `["--jobs", "0"]` to `_run_generate` — the CLI's own
auto-sized default, picked because "Process all" is the slow whole-project
run where parallelism pays off most (e.g. several facades each pulling in
most of a large cloud). `_generate_selected` (Process selected,
`Ctrl+Shift+R`) still calls `_run_generate(["--only", name])` with no `--jobs`
— usually 1-2 items, where parallelism buys little. The background render
queue (`_bg_spawn`) is untouched too — it's not time-constrained the way an
interactive "Process all" click is, and batches items as they go dirty rather
than all-at-once. If a project's clouds are too large for what `--jobs 0`
auto-picks, there is no GUI control to lower this — only the CLI's own
`--jobs N` gives an explicit worker count.

`--jobs 0` = auto, `--jobs N` = N workers — opt in only for small clouds or
high-RAM machines. The parallel path uses a `ProcessPoolExecutor` with the
**fork** start method so workers inherit the cloud copy-on-write via module
globals (`_WORKER_CLOUD` / `_WORKER_COLORS`) — no pickling of the multi-GB
arrays. Each worker writes its own PNG and returns a metadata dict; results
are reassembled in definition order.

**`--jobs 0` sizes itself from both CPU cores and available RAM, not a flat
cap (v0.16.0).** `_default_auto_jobs()` (`cli.py`) replaces the old flat
`min(cpu_count, 4)`: it reads `MemAvailable` from `/proc/meminfo`
(`_available_ram_gb()`), reserves `_RAM_GB_RESERVED = 4` GB on top of that,
and budgets a per-worker GB figure — floored at 1, capped at
`_AUTO_JOBS_CEILING`. When `/proc/meminfo` can't be read (non-Linux, or the
file's unexpectedly missing/malformed), `_default_auto_jobs()` falls back to
the old flat `min(cpu_count, 4)` — same behavior as before this existed.

**Incident (v0.18.0 → v0.18.1 fix): a real OOM crash on a 20-core/64 GB
desktop.** Confirmed via `journalctl -k` (`oom-kill` entries, `Out of
memory: Killed process ... (python)`) during a "Process all" run on a
~200M-point project: the kernel OOM-killer fired with **15 concurrent
`python` worker processes** alive simultaneously (matching
`_default_auto_jobs()`'s v0.16.0-era output exactly for that machine: 20
cores / 64 GB → `budget = 64 - 4 = 60`, `60 // 4 = 15`, `min(20, 15, 16) =
15`), summing to tens of GB of resident memory on top of whatever else was
already running (browser, IDE, terminal — a real desktop is never "just"
cloud2section). Two compounding root causes, both fixed:
1. **`MemTotal` instead of `MemAvailable`.** Sizing off total *installed*
   RAM (a fixed machine property) ignores memory already in active use by
   every other running program at launch time — `_chunk_pts()` in
   `projection.py` already got this right (reads `MemAvailable`);
   `_default_auto_jobs()` didn't. **Fixed**: renamed to `_available_ram_gb()`,
   reads `MemAvailable`.
2. **A flat `_RAM_GB_PER_JOB = 4` GB regardless of what's being rendered.**
   `render_mode="surface"` jobs are far more memory-hungry than `"xray"` —
   especially after v0.18.0's sort-based rasterize, which retains the whole
   in-slab point set for a single `np.lexsort` (a real 222M-point facade at
   2mm/px measured ~21.5 GB peak RSS run sequentially — see the "RAM-bounded
   chunked projection" addendum below). Budgeting every worker at a uniform
   4 GB was already documented as "a rough estimate, not a guarantee," but
   proved unsafe in practice once a project's batch included several large
   surface facades. **Fixed**: `_default_auto_jobs(has_surface: bool)` — the
   full job list is already built before worker count is picked (`run()` in
   `cli.py`), so `has_surface = any(kw["render_mode"] == "surface" for job in
   jobs_list)` is known in advance; when `True`, every worker is budgeted at
   `_RAM_GB_PER_JOB_SURFACE = 10` GB instead of `_RAM_GB_PER_JOB_XRAY = 3`
   GB. This is conservative by design (the scheduler doesn't know in advance
   *which* worker will pull the expensive job, so it assumes any of them
   could) — plain xray-only projects still get a generous worker count.
`_AUTO_JOBS_CEILING` was also lowered from `16` to `8` — a hard backstop
independent of the RAM/core math, since the math alone (even RAM-corrected)
can still scale unboundedly with machine size in a way per-job cost doesn't
reliably track. Recomputing the incident scenario with the fix: 20 cores /
64 GB, surface present → `budget = 60`, `60 // 10 = 6`, `min(20, 6, 8) = 6`
workers — well under the 15 that crashed.

This is still a rough sizing heuristic, not a memory guarantee: a project
with unusually fine `cell_size`, very dense/large clouds, or several huge
surface-mode facades landing on workers simultaneously can still exceed the
per-job budget and should pass an explicit, lower `--jobs N` instead of
relying on `0`.

`geometry.project_to_plane` computes `points @ axis - (origin @ axis)` directly
instead of materialising a `points - origin` (N, 3) copy, saving several GB of
transient memory per section (helps both sequential generation and the GUI
preview).

### RAM-bounded chunked projection (v0.9.1)

Every render in `projection.py` now projects + slab-filters the cloud in
**chunks** instead of whole-cloud arrays:

- `_chunk_pts()` sizes the chunk from `MemAvailable` in `/proc/meminfo`
  (~10% of available RAM, clamped to 2M–64M points; 16M fallback off-Linux).
  Smaller chunks do the same total work — a low-RAM machine just iterates more.
- `_project_filter()` returns only the **in-slab** points as **float32**
  (u, v, w [+ colors]). Plane-relative distances are metres-scale, so float32
  error is < 0.01 mm — irrelevant at ≥ 1 mm pixels. Used by `generate_xray`,
  `generate_surface` and `overlay_section_cut` (which no longer import
  `geometry.project_to_plane`; probe still uses it).
- `generate_xray` builds voxel ids and runs `np.unique` **per chunk**, merging
  the per-chunk unique sets at the end, so no full-cloud int64 array ever exists.
- `generate_surface`'s rasterize step (v0.18.0: a single sort over the
  already RAM-bounded-chunked *retained* set, see the addendum below) is the
  one place that deliberately does **not** loop in `_chunk_pts()`-sized
  pieces — see why below.
- `render_side_view` passes its Z-outlier clip as `generate_xray(v_clip=…)`
  instead of copying the whole cloud through a boolean mask.
- `_load_all_clouds` short-circuits the single-cloud case (no concat buffer);
  `_load_las` avoids the duplicate `.astype` copy of `las.xyz`.

Net effect: per-section transients went from ~80–100 B/point (whole-cloud
float64 u/v/w + filtered copies + int64 voxel ids ⇒ ~25 GB peak on a 225M-point
cloud, which OOM-killed 32 GB machines) to ~12 B/point retained float32 plus
one chunk of transients. The remaining peak is the resident cloud + laspy's own
load-time buffers. `tests/test_projection.py` asserts the chunked pipeline is
bit-identical to a single-pass run.

**Surface mode's sort-based rasterize adds a measured, accepted memory cost
(v0.18.0).** `_rasterize_depth_rgb`'s single global `np.lexsort` over the
retained (already slab-filtered) points is a deliberate exception to the
"always chunk" rule above — sorting per-chunk-then-merging would need its own
merge-of-partial-sorts logic for little benefit, since the retained set is
already RAM-bounded by `_project_filter`'s own chunking. Measured before/after
on the real ANO project's Westfassade facade (222M-point LiDAR cloud,
`--jobs 1`, `/usr/bin/time -v`):

| cell_size | metric | before (two-pass `np.maximum.at` + hole-fill) | after (sort + no hole-fill) |
|---|---|---|---|
| 5 mm/px | wall clock | 56.6 s | 71.5 s (+26%) |
| 5 mm/px | peak RSS | 17.2 GB | 20.2 GB (+18%) |
| 2 mm/px | wall clock | 431.5 s (7 m 11 s) | **91.4 s (1 m 31 s) — 4.7× faster** |
| 2 mm/px | peak RSS | 17.2 GB | 21.5 GB (+25%) |
| 2 mm/px | minor page faults | 211 M | **23.3 M — 9× fewer** |
| 2 mm/px | CPU utilization | 119% (thrashing) | 216% (healthy, close to the 5mm run's 251%) |

This confirms the hypothesis that motivated the whole v0.18.0 change: the old
2mm/px slowdown was dominated by `_fill_interior_holes`'s allocation churn
(visible in the page-fault collapse, not just a memory ceiling), not by raw
point count — removing it collapsed the resolution-dependent blowup almost
entirely. The sort itself does cost something (5mm/px got ~20% slower and
~18% heavier, a real, accepted tradeoff of trading `np.maximum.at`'s
low-memory-but-slow scatter for a faster-but-heavier sort), but 21.5 GB peak
at the worst-measured case still leaves comfortable headroom under the
documented 32 GB minimum spec. No fallback (chunked partial-sort-and-merge)
was needed.

## Reordering elements (v0.4.0)

The Sections tree (`_SectionTree` in `gui.py`) supports drag-drop reordering
**within a category** (facades among facades, etc.; cross-category drops are
rejected). A drop emits `reordered(sec_type, from, to)`; the owner moves the
state list, rebuilds canvas items + tree, and marks dirty. Re-running `run`
emits `sections.json` / the macro in the new order. **Caveat:** the macro is
idempotent by object name, so re-running it does NOT reorder objects already in
an open FreeCAD document — the new order appears in a fresh document.

## Multi-select, Generate button, and right-panel polish (v0.9.4)

**`_SectionTree` selection mode is `ExtendedSelection`** (was `SingleSelection`):
Ctrl/Shift-click selects multiple facades/sections/plans across categories
(cross-category selections are allowed for delete/generate, even though
drag-drop reordering still refuses to move an item between categories).

**Selection is driven by `itemSelectionChanged`, not `currentItemChanged`.**
`currentItemChanged` also fires while ctrl-clicking to extend a selection
(pointing at the just-clicked item, ignoring the rest of the selection), which
is the wrong signal to decide "how many items are selected." `_on_tree_selection_changed`
reads the full selection via `_selected_tree_keys()` (every selected non-root
item's `(sec_type, index)`) and branches once:
- **Exactly one** selected → `_select_item(sec_type, index, from_tree=True)`,
  same single-item flow as before (loads props, highlights the canvas item).
- **Zero or two-plus** selected → `_show_no_props()`: clears `_selected_key`,
  deselects every canvas item, and switches `_props_stack` back to the
  placeholder page. **Parameters are only ever editable for exactly one
  selected item** — this is enforced structurally (the props forms simply
  aren't shown), not by disabling fields.

`_tree_select_item` (syncs the tree FROM a canvas click) now calls
`clearSelection()` before `setCurrentItem()`, so a canvas click always
collapses back to a single tree selection regardless of any prior ctrl-click
multi-select — needed now that `ExtendedSelection` no longer does this for free
the way `SingleSelection` used to.

**`_delete_selected_items`** (was `_delete_selected_item`, singular) deletes
every currently tree-selected item, across however many categories they span.
Deletions within one category are applied in **descending index order** (using
the indices captured once, before any pops) so removing a higher index never
invalidates a still-pending lower one — the same per-item canvas-reindexing
step from the old single-item version just runs once per deleted index. The
confirmation dialog says `Delete 'name'?` for one item, `Delete N selected
items?` for more.

**Generate button — REMOVED in v0.12.0.** The `_btn_generate` button (below
the tree, v0.9.4) and its `_update_generate_button`/`_on_generate_button`
helpers are gone: the background render queue + the on-load staleness check
make images converge automatically, so manual generation is only needed for
special cases and lives in the Process menu (`_gen_all_act` Ctrl+R /
`_gen_sel_act` Ctrl+Shift+R, which key off the single-item `_selected_key`).

**Right-panel polish:**
- The "Overrides (blank = project default)" group box title is gone (now a
  bare `QGroupBox()` — still visually groups the fields, no label text).
- The three top-level right-panel blocks' titles (Clouds/Sections/Parameters)
  are bold via `_bold_group_title()`, which scopes the stylesheet to
  `QGroupBox::title` specifically so nested group boxes (Overrides, Render
  from) don't inherit it.
- Cloud names in the Clouds list are no longer bold (still red when missing).
- `self._tabs` and the sidebar splitter both get an explicit
  `Expanding`/`Expanding` size policy, so the tab widget's outer bounds (tab
  bar included) are forced to fill `h_split` exactly like the sidebar does.

**`_OptSpinInt` step behavior around the floor/blank boundary** (motivated by
`cut_point_size`, default 1, floor 0 = disable): pressing the down arrow used
to get stuck in two ways, both from Qt's default `stepEnabled()` disabling a
direction once `value() == minimum()`:
- **From blank** (value sitting at the sentinel, which equals `minimum()`):
  down was entirely disabled, so a blank field could only ever step *up* —
  fixed by overriding `stepEnabled()` (moved into `_OptBlankMixin`, shared with
  `_OptSpin`) to force down-enabled while `_blank`, so `stepBy`'s
  seed-from-default logic actually gets a chance to run.
- **From the floor** (e.g. at `0`, one above the sentinel): stepping down once
  more used to land exactly on the sentinel, silently re-blanking the field —
  fixed by `_OptSpinInt.stepBy` clamping any post-step value below `_floor`
  back up to `_floor`, and by its own `stepEnabled()` override gating on
  `_floor` instead of `minimum()` so the down arrow visibly disables right at
  the floor instead of one step later. Net effect: `3 → 2 → 1 → 0 → 0 → …`
  (was `3 → 2 → 1 → 0 → blank`), and blank `→ 0` directly on the first down
  press instead of being stuck.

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
  this up for large clouds with many spatially separated sections. (It does
  **merge** into the existing `sections.json` via `_merge_images()` so untouched
  images keep their placement — only the cloud read is unoptimised.)
- Intensity channel not yet used as alternative X-ray accumulation source
- `flip_y` option not yet implemented (may be needed for some FreeCAD versions)

## Facade depth (w_back) migration note

Old GUI versions (before 0.3.0) incorrectly wrote `w_back` for facades when
the user body-dragged them on the canvas. This limited render depth to a small
value instead of the intended ∞. The GUI now strips `w_back` from facades when
loading TOML (`_load_state_from_toml`, `strip_w_back=True`), so re-saving the
project removes the stale values. Explicit `w_back` for facades can still be set
via the props form — it will be written to TOML and honoured by the CLI.
