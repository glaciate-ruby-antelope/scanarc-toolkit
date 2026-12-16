# Exports: layout.py + DXF + IFC + macro

*Python names below (`*.py`, functions) refer to the old app at the git tag
`last-python`; the Rust code mirrors them (rust-cli/src, rust-gui/src).*


**`layout.py` is the single source of the flat-layout geometry.**
`compute_layout(meta)` / `load_layout(sections.json)` turn rendered-image
metadata into a `Layout` of frozen placement primitives (all mm):
`ElementLayout(name, kind, image, datum_a/b, section_line)` in
sections.json order, plus `z0_line` and the scaled datum `arm`. Band math
and layout constants live here, re-exported by `freecad_macro` (see
docs/freecad-macro.md) for back-compat.

## Sticky layout anchors

**The world→sheet mapping is pinned once computed**, in sections.json's
`"layout"` key. A re-render routinely comes back with different extents
(deeper slab, cell-size change, float drift), and a from-scratch layout
derives scale/band-zeros/column-X from those extents — so a single
re-render could shift content already traced in FreeCAD. The first
`load_layout(path, persist=True)` (every real CLI export path) writes the
computed anchors back: `scale`, `plan_datums`, `datum_zero_y`/
`image_zero`, `columns` (per-element `"<kind>:<name>" → {x, right}`).
**Stored anchors always win** — a re-rendered image grows/shrinks around
its fixed column anchor; only genuinely new elements get placed (appended
right of existing columns). Deleted elements' columns are kept (FreeCAD
objects may still reference them); rename patches the column key; `run`
carries the key through its sections.json rewrite. Consequence: reordering
elements no longer re-flows existing columns, only new ones follow list
order. Escape hatch: delete the `"layout"` key to re-flow from scratch (a
meta without the key computes exactly as before this feature existed).

**Absolute heights** (`zero_z_m`): when every facade/section image lies
over 100 m from height 0 (a georeferenced cloud whose local zero altitude
is blank or 0), the Z0 line stands for the lowest whole metre of them
instead of 0, and the Z0 text says so ("+692.00 = 692 m ü. M."). Without it
facades sat hundreds of metres above the plans. Pinned in the anchors like
the rest; absent (and nothing changes) when it is 0. Per-element DXFs use
the same line.

## Three emitters consume a `Layout`

- **`freecad_macro.render_macro(layout, warnings=None)`** — the `.FCMacro`
  text. Output is pinned **byte-for-byte** by golden files in `tests/data/`
  (`rust-cli` tests) — regenerate goldens ONLY for a deliberate,
  reviewed macro-template/layout change, never to make a refactor pass.

- **`dxf_export.write_dxf(layout, dxf_path, proj=None)`** — combined sheet:
  DXF R2010, `$INSUNITS=4` (mm), one layer per element + a `Z0` layer.
  Images are `IMAGE`/`IMAGEDEF` referencing PNGs **relative to the DXF
  file**; insert point is each tile's bottom-left. Datum crosses = 2 LINEs
  + a POINT; everything flat at **z=0** (the macro's Z=−100mm is
  FreeCAD-only). Missing PNGs/tiles warn but still write the reference.
  `PIL.Image.MAX_IMAGE_PIXELS` is disabled in `layout.py` (renders exceed
  PIL's decompression-bomb limit). FreeCAD's own DXF *importer* ignores
  IMAGE entities entirely (use the macro for FreeCAD).

- **`dxf_export.write_dxf_split(layout, out_dir)`** — one DXF per element
  next to the PNGs, image referenced by **basename only** (matches
  PointCab's per-slice exports). Verticals in element-local coordinates —
  P1 at X=0, real-world Z=0 at Y=0 with a local `Z0` line. Plans keep
  real-world XY. `export dxf` writes sheet+split by default; `--no-split`
  opts out. **Filename carries the drawing number** — derived from the
  rendered PNG's own basename stem, matching the FreeCAD Level label (see
  docs/print-pages.md for numbering).

- **`ifc_export.write_ifc(layout, ifc_path)`** — IFC4 via **ifcopenshell**
  (core dep — the FreeCAD 1.1 Flatpak ships only a disabled stub).
  Hierarchy mirrors the macro: IfcProject → IfcSite "Site" → IfcBuilding →
  one **IfcBuildingStorey per element**. Each storey holds textured image
  quads (IfcBuildingElementProxy + IfcTriangulatedFaceSet +
  IfcImageTexture) + IfcAnnotation polylines for datums/section line.
  IfcSurfaceStyle carries both `IfcSurfaceStyleRendering` (white opaque —
  without it the quad stays untextured grey in some viewers) and
  `IfcSurfaceStyleWithTextures`. Texture rendering is viewer-dependent
  (Bonsai/BlenderBIM renders it; many viewers only show the quad), so each
  storey also gets an IfcDocumentReference to the **original
  full-resolution PNG, never a tile crop**. Length unit = mm; geometry
  flat at z=0. Output passes `ifcopenshell.validate` with zero errors.

A headless-FreeCAD `.FCStd` export existed briefly and was removed — the
`.FCMacro` already gets any FreeCAD user to a ready-to-trace document; a
one-shot snapshot artifact was redundant maintenance surface.

## CAD tiling (`layout.compute_image_tiles`)

A lossless alternative to lossy single-sidecar downsampling, shared by all
three exporters, **opt-in** via `[project] tile_big_png = true` (default
`false`, project-level only; GUI: Project settings > Settings tab "Create
tiles for PNG"). The GUI offers to turn it on when a render first
exceeds a budget -- see docs/gui-behavior.md's "Too big for CAD" prompt.

Two independent CAD-compatibility ceilings apply to every rendered PNG:
- `_CAD_DECODE_BUDGET = 96 MB` — decoded-byte allocation ceiling
  (Qt-based CADs, QCAD/LibreCAD, silently refuse a raster past this).
- `_CAD_TEXTURE_PIXEL_BUDGET = 8000×8000 px` — GPU-texture pixel-area
  ceiling (`Image::ImagePlane` is GPU-textured Coin3D/OpenInventor
  `SoTexture2` — independent of colour mode/bytes-per-pixel; a greyscale
  render can sail past the byte budget while still exceeding this one).
- `CAD_TEXTURE_MAX_SIDE = 16384 px` — longest side (GL_MAX_TEXTURE_SIZE);
  a long thin section under the area budget showed white in FreeCAD.
  A `_cadview` of the wrong size is redone even if newer than its source.

Default (untiled) behaviour: an oversized image is downsampled (X-ray: BOX filter + greys snapped back to the source's own levels, so the sidecar stays small; colour: LANCZOS)
into a single shared `<name>_cadview.png` sidecar — genuinely lossy.

**With `tile_big_png = true`**: `compute_image_tiles` crops the
full-resolution PNG (by pixel index, never resampled) into a grid of
**fixed `_CAD_TILE_SIZE_MM` = 5×5 m real-world tiles** — deliberately not
sized to just clear the budget — writing
`<stem>_cadtile_r{row}_c{col}.png` sidecars (mtime-cached). The common
case (image already fits both budgets, or source missing) returns a
**single-entry list identical to the whole-image placement**, so every
consumer's untiled path is byte-for-byte unchanged. A tile that still
exceeds a budget at the fixed 5m size (only reachable with unusually fine
manual `cell_size`) is emitted anyway with a warning — **tile size is
fixed by design, never auto-subdivided**.

Toggling the setting needs **no re-render** (export-time-only) but sweeps
the *other* mode's sidecar(s) (`_sweep_stale_tiles`/`_sweep_stale_cadview`)
so switching back and forth never leaves both kinds on disk. `
_sweep_stale_tiles` also deletes any `<stem>_cadtile_r*_c*.png` not in the
current grid on every call (a re-render can change tile count).

**Tile grid anchoring (real report, fixed):** row/col indices are cell
positions on a lattice **fixed in world space** (multiples of
`_CAD_TILE_SIZE_MM` from world 0), not renumbered from the current render's
own image corner. A render's content bounds routinely shift on a re-render
(deeper slab, coarser cell_size, simply more of the cloud captured) — if
the grid were anchored to the image's own corner, tile `R0C0` meant
"whatever is currently top-left", and since FreeCAD's macro upserts a tile
by that name **in place**, the same object would silently reposition to
show a different real-world patch of the building on every re-render,
orphaning any Draft geometry traced over it (this is what a user saw as
"the section moved" after only changing slab depth — confirmed with a
live double-run of the generated macro against the same document, not just
comparing exported files). World-lattice anchoring means tile `R7C3`
always names the same 5×5 m patch; a re-render only touches the tiles
whose content actually changed. Trade-off: since a render's bounds are
essentially never lattice-aligned, this can need one more edge row/column
than the old corner-anchored grid did — never more than that, and empty
edge crops are dropped the same way as always.

**FreeCAD macro consumption**: `_upsert_image_tiles(base_name, base_label,
tiles)` either upserts a single `Image::ImagePlane` (untiled) or files one
per tile into a new `<base_name>Tiles` group — idempotent across re-runs
including tiled↔untiled switches and shrinking grids (stale tiles removed).
`cli._unlink_render_artifacts`/`gui._drop_render_metadata` sweep
`_cadtile_r*_c*.png` plus legacy `_cadview.png`/`_fcview.png`/
`_dxfview.png` names on rename/delete.

Both ceilings, and the tiling mechanism, apply identically to
`freecad_macro`/`dxf_export`/`ifc_export` — an oversized render emits
several IMAGE/IMAGEDEF pairs or quads per element instead of one.

## `cloud2section export images`

A fourth, deliberately dumb export: copies every rendered full-resolution
PNG (sections.json's own `filepath`s, pre-tiling originals) as-is into a
folder (default `<files>/Images/`, old layout `<Project>_images/`) — **no DXF, no macro, no IFC, no
tiling/placement**. For workflows that want the raw renders for external
placement. Missing source PNG is skipped with `[WARNING]`.

## GUI

**File → Export**: Export DXF… / Export IFC… / Export FreeCAD Macro /
Export Images…. `_run_export(kind)` saves the project, then
`_ensure_ready_for_export` checks staleness (names missing from
sections.json, PNGs missing on disk, or dirty/inflight in the background
queue) and offers to render first — export is chained behind that render.
Runs on a dedicated `_export_proc`; DXF/IFC get an overwrite-confirmation
dialog (macro/images never prompt). Unlike the idempotent macro, DXF/IFC/
images are one-shot snapshots — re-export after changes.

**CLI**: `cloud2section export dxf|ifc|macro <toml> [-o out]`. All are pure
transforms of `sections.json` (no cloud access), error helpfully if it
doesn't exist yet. Defaults land in `<files>/CAD/` (old layout: beside the
TOML) as `<Project>.dxf` / `.FCMacro` (`proj.name.replace(" ", "_")`).
