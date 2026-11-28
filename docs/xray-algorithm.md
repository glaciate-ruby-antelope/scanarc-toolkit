# X-ray / surface rendering algorithm

*Python names below (`*.py`, functions) refer to the old app at the git tag
`last-python`; the Rust code mirrors them (rust-cli/src, rust-gui/src).*


## projection.py — generate_xray()

1. Project all cloud points onto section plane → local (u, v, w)
2. Filter: `w_min ≤ w ≤ w_max` (slab)
3. Assign each point to 3D voxel index `(row, col, layer)`
4. `np.unique(vox_3d)` — dedupe (each voxel counts once)
5. `np.bincount(unique_2d)` — count occupied layers per 2D cell
6. Sqrt tone mapping, invert (dense=dark), `np.flipud` (row 0 = top)
7. Return 8-bit greyscale PIL Image (`mode="L"`)

All numpy, no Python loop over points.

**Grid-limit auto-coarsening** (`fit_cell_size`, called from
`_finalize_grid_bounds` so every render path -- xray, plan regions,
surface, streaming or not, and the previews -- shares it): if the image's
margined extent at the requested `cell_size` exceeds `_MAX_GRID_CELLS`
(400M px), the cell is coarsened to the smallest 0.1 mm step that fits
instead of failing the element (real report: a 153 x 110 m street-scan
floor plan at 5 mm used to be silently skipped -- it now renders at
6.5 mm). Every full-resolution generator returns the effective
`cell_size`, which the CLI records in sections.json and logs, with a
`[WARNING]` (`cli._warn_if_coarsened`) only when the grid limit -- not
surface mode's density `auto_cell` -- caused it. Past 10x the requested
cell AND past 50 mm (the larger of the two) it still raises "Grid too large": an extent that big is
almost always a coordinate-frame bug (see `cli._cloud_frame_mismatch`)
and must fail loudly.

## projection.py — generate_surface()

Depth-buffer render — outermost surface only, not the interior.

1. Project + slab-filter as above.
2. **Auto cell size** (`_auto_cell_size`, CLI always sets it for surface):
   coarsens `cell_size` to in-slab density so each pixel holds ~2 points,
   clamped to `[project cell_size, 0.10 m]`.
3. Compute pixel indices `(row, col)` (same grid as xray).
4. **Single-pass sort-based rasterize** (`_rasterize_depth_rgb`):
   `flat_idx = row*n_cols + col`, `order = np.lexsort((-w_f, flat_idx))`
   groups points by pixel with the frontmost point first; one vectorised
   pass yields both `pix_depth` (max w) and `pix_rgb` (frontmost colour, or
   mid-grey if no RGB).
5. **Dilation** (`_dilate_points`): each filled pixel gets a `point_size`²
   (or disk, above `_CIRCLE_THRESHOLD`) footprint, **depth-aware** — a
   target pixel is only grown into when the growing point is nearer the
   camera than the current occupant. **Must stay depth-aware — do not
   simplify to "last write wins."** Removing this once made facades
   see-through into interior rooms (facade exterior commonly has coverage
   gaps while the interior is denser, so non-depth-aware growth lets the
   denser interior win regardless of which side of the wall it's on).
   Same reasoning applies to the cross-cloud merge in the per-cloud-override
   path.
6. Compose white where still empty (**no interior hole-fill** — removed;
   a coverage gap renders as a visible pinhole). `cell_size` and
   `point_size`/`cloud_point_sizes` are the two manual levers to compensate.
   `np.flipud`, return 24-bit RGB.

RGB loading: LAZ/LAS `las.red/green/blue` (16-bit → /256 → uint8); E57
`colorRed/Green/Blue` (float 0-1 or 0-255 → normalised to uint8).

**Surface-mode facades render slower than pixel-count alone predicts** —
fine `cell_size` used to be much worse due to a since-removed interior
hole-fill (an iterative border-BFS over the whole pixel grid, cost scaling
with `1/cell_size²`, independent of point count) and a since-fixed two-pass
rasterize; both are resolved (step 4/6 above are current). Cell size (GUI:
Project settings > Settings tab) remains the lever for pixel-count-bound
cost; surface mode's point-bound costs (project+filter, the sort) don't
shrink with `cell_size`.

## projection.py — generate_xray_plan_regions()

Plan-only xray variant that lets a plan carry rectangular XY **regions**
(`PlanRegionDef`), each with its own `z_bottom`/`z_top` overriding the
plan's global range just within that rectangle — one floor plan spanning
mixed ceiling/floor heights as a single composed image. Deliberately does
**not** touch `generate_xray()` — a plan with no regions still renders
through the unmodified original path, so this only activates when regions
are actually present.

Since a plan is always axis-aligned in world X/Y/Z (u_hat=X, v_hat=Y,
n_hat=Z — no rotation), this works directly off `points[:, 0:3]` instead
of the general plane-projection machinery facades/sections need.

1. Chunked scan (same `_chunk_pts()` chunking as everywhere else): for
   each point, compute a *per-point* effective `(w_min, w_max)` — starts
   at the plan's global range, overridden by each region whose rectangle
   the point's XY falls inside, walked in list order (**later region in
   the list wins on overlap** — regions are conceptually stacked
   back-to-front). Each region's rectangle can be rotated about its own
   center (`PlanRegionDef.angle_deg`, 0.0 = axis-aligned); the "point's XY
   falls inside" test is `_region_mask` (shared with `_stream_point_masks`,
   so the in-memory and streaming region renders can't drift apart) —
   `regions` tuples carry the RAW, unnormalised diagonal corners plus the
   angle, `(p1x, p1y, p2x, p2y, angle_deg, z_bottom, z_top)`, not a
   pre-sorted min/max box: independently normalising a rotated rectangle's
   x/y per axis loses the corner pairing needed to derive its true extent
   (a 45°-rotated unit square's diagonal corners can normalise to a
   zero-width box). The `angle_deg == 0.0` branch stays the exact
   pre-rotation min/max comparison, so every unrotated project's output is
   bit-identical to before this was added.
2. Keep only points passing their own effective range; retain their
   per-point `(w_min, w_max)` alongside `(u, v, w)`.
3. Grid bounds (`_compute_grid_bounds`) computed from the retained set —
   this is what lets a region extend the image bounds to cover an area the
   plan's global range alone would have excluded entirely.
4. Voxel-depth encoding uses each point's *own* effective range (not one
   shared plan-wide range) to place it in its local `n_voxel_layers` bins,
   then the identical bincount/tone-map tail as `generate_xray` (factored
   into a shared `_tonemap_xray()` helper so the two can't tone-map
   differently).

**xray only** — `generate_surface`'s depth-buffer algorithm hasn't been
extended for regions; a surface-mode plan with regions renders using just
the plan's global range plus a `[WARNING]`, not silently ignored.

## geometry.py — define_vertical_plane()

Facades and sections are always vertical. From two XY picks P1, P2:
- `u_hat` = normalised (P2 - P1) in XY (along facade)
- `v_hat` = (0, 0, 1) always (up)
- `n_hat` = cross(u_hat, v_hat) = (u_hat[1], -u_hat[0], 0) (plane normal)
- Positive `w` is always the camera/scanner side (outward from the wall) —
  asserted by `test_geometry.py`.

Plans: u=world X, v=world Y, n=world Z.

## Facade slab model

The section **plane** sits at the wall surface (the picks). Facades are
**fixed and non-configurable**: always plane (`w=0`) to full depth behind
(`w=-∞`). `w_front`/`w_back`/`slab_depth` on `[[facades]]` are accepted for
schema/round-trip compatibility but **completely inert** —
`cli._vertical_bounds`'s facade branch ignores them.

For **cut sections**, the slab sits in the direction of the cut:
`[w_back depth] → cut plane → [w_front slab, default 2.0 m] → (viewing dir)`.
`w_back` (default 0) also renders depth behind the viewer.

**Sign convention** (`cli._vertical_bounds` returns `(w_min, w_max)`,
positive `w` = camera side): facades fixed at `(-∞, 0)`; sections map
`w_front → -w` (cut direction), `w_back → +w`. The GUI's direction triangle
(`canvas.py`, `FacadeItem._uvn`) and the props-panel "Depth in
front"/"Depth behind" labels follow this same `-w`/`+w` split. **If you ever
touch `_vertical_bounds` or the section branch of `canvas.py`'s
`_corners_scene`/`_move_front`/`_move_back`, change them together** — this
convention has regressed more than once.

## render_mode and point_size

`render_mode`: project-level default `"xray"`, overridable per section.
- `"xray"` — voxel accumulation + sqrt tone mapping (plans/sections default).
- `"surface"` — depth-buffer, outermost point's RGB (facades default).
  Auto-falls-back to xray if the cloud has no usable RGB (`rgb.max() < 5`).

Three effective modes: xray (greyscale, full depth), surface RGB, xray+cut
overlay (sections: xray base + black thick points at the cut plane).

**Plan cut** (`cut_z`, `cut_point_size`): same marks and 5 cm band as a
section, at height `cut_z`. Opt-in: no `cut_z` means no cut, so old
projects and the recorded cases render as before. A region's `cut_z`
applies inside its rectangle (absent = the plan's, only if within the
region's Z range: a split level never cuts the floor below; last region wins, like
the slab); regions count only in xray, as for the slab. One per-point rule
(`CutSpec::hits`) serves both the in-memory and the streaming render.
sections.json gets `"cut_z"` only when a cut is drawn; the GUI's staleness
check compares it.

**Point size: 2px default, manual per-cloud override only — no automatic
per-cloud sizing.** `point_size` (project/section/plan scalar) defaults to
`1`, a sentinel for `_DEFAULT_SURFACE_POINT_SIZE = 2`, unless a cloud has a
`cloud_point_sizes` entry. An earlier version auto-derived per-cloud splat
size from density ratios; removed (opaque, and couldn't guarantee
solidity for large density mismatches) — **do not reintroduce automatic
per-cloud sizing**; use `cloud_point_sizes = { cloud_name = pixels }`
explicitly instead. An explicit non-default `point_size` (≠1) is a legacy
override and wins uniformly, bypassing the per-cloud table. No GUI control
for `point_size` itself; GUI's "Render from" group (`_CloudRenderRow`) has
a spin box per row that writes `cloud_point_sizes` (only values >1 stored).

**"Render from" has one row per individual cloud** (`_render_from_rows`) —
each row's checkbox/point-size control writes `cloud_point_sizes` for just
that one cloud.

## Ink/paper: transparent + dark-background PNGs

Two independent project-level booleans, no per-element override:
- **`transparent_background`**: opaque (paper colour) vs. real alpha
  channel — for viewing in a CAD app's dark theme.
- **`dark_background`**: light ink on dark paper (`True`) vs. dark ink on
  light paper (`False`).

`transparent_background` defaults `false` at the TOML level (old/CLI
projects unaffected); a brand-new **GUI** project defaults it `true`.

`dark_background`, when not given explicitly, defaults to whatever
`transparent_background` is (`project.from_toml`, since v0.55.0) rather
than a fixed value:
- **opaque** (`transparent_background` false or absent): `dark_background`
  defaults `false` too — the old dark-ink-on-white-paper behaviour,
  completely unaffected by this.
- **transparent**: `dark_background` defaults `true` — a change from
  pre-v0.55.0's flat `false` default. A transparent render's baked-in ink
  is a GPU texture that FreeCAD's `ScanArcLightDark.FCMacro` can only ever
  darken live, never brighten (see below); defaulting to black ink there
  meant a project with no explicit `dark_background` key rendered an ink
  polarity invisible on FreeCAD's own default dark viewport, with no live
  fix available. Set `dark_background = false` explicitly on a transparent
  render meant for a light-background/non-FreeCAD CAD target (e.g.
  Vectorworks) that needs dark ink baked in instead; set it explicitly
  `true` on an opaque render that wants light-on-dark despite not being
  transparent (real black paper fill, see below).

A brand-new **GUI** project sets both flags explicitly `true`, matching
this rule (transparent → dark ink default) rather than relying on it.

No blending/anti-aliasing anywhere in the rasterizer (every render is a
hard per-pixel choice) — so ink/paper conversion is a lossless
reinterpretation, never an approximation.

- `generate_xray(..., transparent, dark_background)`: `ink, paper = (255,0)
  if dark else (0,255)`. Opaque mode tone-maps `paper + (ink-paper)*acc_norm`;
  transparent mode (`'LA'`) bakes flat `ink` into grey channel, density as
  alpha only.
- `generate_surface(...)`: real point colours never altered; `dark_background`
  only picks the opaque empty-pixel fallback (black vs white). Transparent
  mode unaffected by `dark_background` (alpha=0 either way).
- `overlay_section_cut(..., dark_background)`: cut-mark ink follows
  `dark_background` directly, not `img.mode`.

A transparent render's baked-in ink still re-tints live inside FreeCAD via
Shape Appearance colour (GL_MODULATE multiply against the PNG's RGB) — the
`ScanArcLightDark.FCMacro` utility automates this; see docs/freecad-macro.md.
GL_MODULATE is a pure multiply, which can only ever darken a texture
(`texel * material`), never brighten one (`0 * anything` stays `0`) — so
that macro's live toggle only works reliably starting from the white-ink
default; a project explicitly rendered with `dark_background = false`
(black ink) can be macro-switched to a light background (trivially, since
black stays black) but NOT back to a dark one live — the macro detects this
and warns rather than silently no-op'ing, see its docstring. `dark_background`
also matters for DXF/IFC opened in other CAD (no live re-tint there) and
for opaque dark-background renders (real black fill, not modulatable
alpha).

## Outlier clipping: percentile ∪ gap-connected extent

Image bounds must exclude isolated outliers (birds, stray returns) without
cropping real geometry. A pure percentile clip can crop real sparse
structure (e.g. a chimney far under the percentile threshold gets clamped
into the edge pixel row, smearing it).

Fix: `projection._connected_range(x)` histograms one axis
(`_TRIM_BIN_M = 0.25 m` bins, occupied at ≥ `max(4, N·1e-6)` points) and
walks outward from the densest bin, stopping at a run of more than
`_TRIM_MAX_GAP_BINS = 2` empty bins — gap-connected structure survives.
Both `_compute_grid_bounds` (every render) and `render_side_view` (GUI
preview z-clip) take the **union** of the old percentile/quantile bounds
and this connected extent, so this can never crop more than percentile-only
did. Cached GUI preview and existing PNGs only pick this up after
Regenerate / re-render.

## Image margin

Images get a proportional margin of **10%** of each axis extent on every
side (`_MARGIN_FRAC` in `projection.py`, in `_compute_grid_bounds`). The
project-level `padding` (metres, default 0.0) is an *extra* absolute margin
on top. Shared helpers `_compute_grid_bounds()` / `_project_to_pixels()`
back both `generate_xray()` and `generate_surface()`.
