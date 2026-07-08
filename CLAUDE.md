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

The section **plane** is placed at the wall surface (at the picks). The rendered
volume is asymmetric, and — this is the one place facades and sections use
*opposite* conventions for which side of the plane `w_front` extends into (see
"Facade vs section: which side is `w_front`?" below for why):

```
camera  →  [w_front cap]  →  facade plane  →  [w_back depth]  →  ...
                1.0 m (default)                   ∞ (default)
```

- `w_front` (default `1.0` m): thin slice toward the camera — captures scanner
  noise and any elements in front of the wall. Keeps the image clean.
- `w_back` (default: all): everything behind the plane — the full wall, floors,
  roof structure. Set an explicit value to exclude distant noise.

For **cut sections** the slab sits on the *opposite* side from a facade's
`w_front` — in the direction of the cut (the GUI's direction triangle points
this way), not toward the camera:

```
[w_back depth]  →  cut plane  →  [w_front slab]  →  (the direction you're looking)
 0.0 m (default)                    2.0 m (default)
```

Set `w_back` (or legacy `slab_depth`) to also render some depth behind the
viewer, on the camera side of the cut.

Legacy: setting `slab_depth` on a `[[facades]]` entry is still accepted and
maps to `w_back` (old symmetric behaviour no longer applies).

#### Facade vs section: which side is `w_front`?

`cli._vertical_bounds` returns `(w_min, w_max)` in the plane's `w` (normal)
coordinate, where **positive `w` is always the camera/scanner side** (outward
from the wall) — this part never changes and is asserted by
`geometry.define_vertical_plane` / `test_geometry.py`. What differs is which of
`w_front`/`w_back` maps to positive vs negative `w`:

- **Facades**: `w_front` → `+w` (camera side), `w_back` → `-w` (into the
  building). Unchanged since introduction.
- **Sections**: `w_front` → `-w` (the direction of the cut), `w_back` → `+w`
  (behind the viewer, camera side). **Flipped from facades on purpose.**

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

`point_size` (default `1`, TOML-only — see below) sets the square footprint in pixels
per point for surface mode. The splat is **depth-aware** (a far point never overwrites
a nearer one) and a follow-up **interior hole-fill** closes enclosed gaps from the
nearest surface pixel, so the result is a clean solid surface instead of horizontal
streaks. The exterior background stays white. Because surface mode also **auto-sizes
the pixel** to the point density (see `auto_cell` / `_auto_cell_size`), a sparse
photogrammetry roof already renders solid at `point_size = 1` *when rendered alone*.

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

**The default splat size was raised from 1px (true native) to 2px in
v0.16.0** — `_DEFAULT_SURFACE_POINT_SIZE` in `projection.py`, consulted at two
spots inside `generate_surface`: the `point_size_overrides.get(cid,
_DEFAULT_SURFACE_POINT_SIZE)` fallback for an unmentioned cloud, and the
"no overrides at all" fast path, which now also calls `_depth_aware_splat`
(it used to skip splatting entirely there, since true 1px native needed no
splat step). Reasoning: true native size still read as faintly see-through
too often in practice — even with the resolution-aware interior hole-fill
(below) closing small gaps — and a 2px footprint is a small enough square
splat (well under `_CIRCLE_THRESHOLD`, so it doesn't become a disk) to read
as solid by default without the blocky look of a larger override. This only
moves the **sentinel's** target value; the sentinel mechanism itself (`1` =
"use the default, consult the per-cloud table"; anything else = "explicit
legacy uniform override, bypass the per-cloud table entirely") is unchanged,
so `cloud_point_sizes` overrides keep working exactly as before.

Real-world coverage gaps in a native-size render (grazing angles, occlusion,
sensor noise) do not read as see-through pinholes: `_fill_interior_holes` runs
a small morphological **closing** pass (dilate the filled mask by a radius,
then erode back) before flood-filling the exterior from the image border —
this only changes which pixels the border flood is *allowed to travel
through*, not which pixels actually get filled or how large they render. A
narrow (few-pixel) gap between native-size points would otherwise chain a
true interior region to the border and get misclassified as exterior
background; closing corrects that classification so the gap fills from its
nearest real point's colour instead of staying white, without any point
growing larger than its true size.

**The closing radius is resolution-aware, not a fixed pixel count
(v0.13.8).** `_close_radius_px(cell_size)` returns
`max(1, round(_CLOSE_RADIUS_MM / 1000 / (2·cell_size)))` — before this, the
radius was a hardcoded `1` px, which bridges a real-world gap of
`2·1·cell_size`: 10 mm at the old 5 mm/px default, but only **4 mm** once a
project's `cell_size` is lowered to 2 mm. Grazing-angle real-world coverage
gaps (window reveals, returns, any surface steeply angled to the *actual
scanner's* incidence, not the render axis) have a roughly fixed physical
width regardless of output resolution — so a facade that rendered perfectly
solid at 5 mm/px could start showing those same gaps as see-through exterior
background purely because the grid got finer, with no change to the actual
scan coverage. `_close_radius_px` keeps the bridged real-world distance close
to `_CLOSE_RADIUS_MM` (10 mm) as `cell_size` changes, and is floored at 1 px
so already-coarse auto-cell-sized renders (e.g. a sparse photogrammetry roof
at ~18 mm/px) are unaffected — it only ever grows the radius for finer grids,
never shrinks below the old fixed-`1`-px behaviour. `generate_surface` computes
it from the *effective* `cell_size` (after `_auto_cell_size` coarsening) and
passes it into `_fill_interior_holes(pix_depth, pix_rgb, close_radius)`.

This only affects the interior/exterior *classification* of empty pixels —
same as before, it changes nothing about which pixels actually get filled or
how large any point renders, so raising resolution keeps its real detail gain
(sharper edges, no bigger splats) while not silently reintroducing pinholes
that used to be masked by a coarser grid's wider effective bridging.

**This does not fix everything a coarser grid used to paper over.** A
surface region whose true point spacing exceeds twice `_CLOSE_RADIUS_MM`
(any grazing angle severe enough) still shows through regardless of
`cell_size`; the remaining manual lever there is a per-cloud
`cloud_point_sizes` override (splat footprint) on that specific
facade/section/plan, or denser source data — see "Per-cloud manual
point-size override" above.

**Every whole-pixel `point_size` step visibly changes the render (v0.13.4)** —
`_depth_aware_splat` maps a splat size to a pixel radius via
`half = point_size - 1` (was `point_size // 2`), so every increment beyond `1`
grows the footprint by one ring, with no wasted step (the old `// 2` mapping
paired up consecutive integers — `2` and `3` gave an identical 3×3 footprint,
`4` and `5` an identical 5×5 — so nudging a size up by one visibly did nothing
about half the time). **This changed what an existing numeric `point_size`/
`cloud_point_sizes` value of 3 or more looks like** (bigger footprint than
before `v0.13.4`; `1` and `2` are unaffected).

**Large manual overrides use a disk, not a square, above `_CIRCLE_THRESHOLD`**
— once `half` exceeds the threshold, `_depth_aware_splat` switches from a
filled square to a filled disk of the same radius, softening the blocky
"mushy" look of a large splat by ~21% (the corner area of a square vs its
inscribed circle) without reducing the coverage radius. Small splats (at or
below the threshold) stay square, unchanged.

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
slab_depth  = 50.00
render_mode = "surface"   # override for this facade
# point_size not set: every cloud renders at native size by default
```

#### Per-cloud manual point-size override

A specific facade can still be genuinely too sparse for one of its clouds
(e.g. a LiDAR scan that's thinner than usual over that particular wall) —
reading as faintly see-through at native size. Rather than the blunt,
bypass-everything `point_size` scalar above, `[[facades]]`/`[[sections]]`/
`[[plans]]` can carry `cloud_point_sizes = { cloud_name = pixels, ... }`: a
per-cloud manual nudge that substitutes just that cloud's splat size, leaving
every other (unmentioned) cloud at native size. `generate_surface`'s 7th
return value, `auto_sizes`, reports `{cloud_id: 1}` for every distinct cloud
present regardless of whether it's overridden — always `1` now, since there's
no more per-cloud auto-derivation to report — which `cli.py` translates to
`{cloud_name: 1}` and stores in `sections.json` as `cloud_point_sizes_auto`.
**Since v0.13.6 nothing reads that field any more** (it existed for the GUI's
grey ghost hint, removed below); it's vestigial metadata, kept only because
stripping it would touch the render pipeline for no behavioural gain.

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

**`view.X = -30.0` (v0.15.2).** The title block sits on the page's right
edge (rotated, occupying roughly its own ~6cm width the full height of the
page), so a view centred on the *full* page reads as visually off-centre —
shifted right — inside the actual drawable space once the title block is
accounted for. `-30.0` (mm, half the ~6cm strip) nudges the DraftView left so
it reads as centred in that remaining space instead. `Y` is left alone — the
default vertical placement already looked right. This is a fixed constant
tied to this one specific A3 template's title-block geometry, not derived
from `proj`/the element.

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
4. `np.maximum.at(depth, flat_idx, w_f)` — per-pixel maximum w
5. Winner mask: `w_f == depth[flat_idx]` — one winner per pixel (frontmost point)
6. Build per-pixel `pix_depth` (max w) + `pix_rgb` (winner colour, or mid-grey
   if cloud has no RGB)
7. **Depth-aware splat** (`_depth_aware_splat`): give each point a `point_size`²
   footprint, but a target pixel is overwritten only when the splatting point's w
   is greater than what already occupies it — so a far point can never smear over
   a nearer surface. Order-independent (each target keeps the frontmost source in
   its footprint). Replaces the old last-write square kernel, which produced
   horizontal streaks on sparse clouds.
8. **Interior hole-fill** (`_fill_interior_holes`): flood the exterior (empty
   pixels reachable from the image border) and leave it white; fill only enclosed
   interior holes from the nearest filled pixel via a depth-aware grassfire
   (prefers the front/highest-w neighbour on ties). Closes pinholes so sparse
   photogrammetry roofs read as a solid surface once the splat has connected the
   points into a mass.
9. Compose white where still empty, `np.flipud`, return 24-bit RGB (`mode="RGB"`)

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
Current: **0.16.0** (pyproject.toml carries the same version — keep in sync)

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

**`--jobs 0` sizes itself from both CPU cores and total RAM, not a flat
cap (v0.16.0).** `_default_auto_jobs()` (`cli.py`) replaces the old flat
`min(cpu_count, 4)`: it reads `MemTotal` from `/proc/meminfo`
(`_total_ram_gb()`), reserves `_RAM_GB_RESERVED = 4` GB for the OS/other
processes, and budgets `_RAM_GB_PER_JOB = 4` GB per worker — a deliberately
rough per-job estimate (CLAUDE.md's own "Generation concurrency & memory"
section above documents actual per-section memory as highly variable, from
well under 1 GB to double digits depending on cloud size/density and
`cell_size`) picked to keep a 32 GB machine (the documented minimum spec) at
a sensible ~6-7 workers rather than the old flat 4, while scaling up
further on a 64 GB "standard" spec machine. The result is
`min(cpu_count, ram_jobs, _AUTO_JOBS_CEILING=16)`, floored at 1. When
`/proc/meminfo` can't be read (non-Linux, or the file's unexpectedly
missing/malformed), `_default_auto_jobs()` falls back to the old flat
`min(cpu_count, 4)` — same behavior as before this existed. This is a rough
sizing heuristic, not a memory guarantee: a project with unusually fine
`cell_size` or very dense/large clouds can still exceed the per-job budget
and should pass an explicit `--jobs N` instead of relying on `0`.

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
- `generate_surface` fills the depth buffer with chunked `np.maximum.at`
  passes (buffer is float32; winner test is exact float32 equality).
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
