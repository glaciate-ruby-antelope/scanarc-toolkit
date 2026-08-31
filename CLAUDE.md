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
(for any other CAD) or an **IFC4** file — see "Exports" below.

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
│   ├── cloud_clean.py   voxel-grid point-cloud cleaning + scan-group caching (numpy only)
│   ├── project.py       TOML loader + dataclasses (Project, SectionDef, PlanDef)
│   ├── layout.py        sections.json → flat-layout primitives shared by every exporter
│   ├── freecad_macro.py .FCMacro emitter (consumes layout.py's Layout; optional TechDraw print pages)
│   ├── template_svg.py  per-page-kind SVG template variants (north sign / scale bars)
│   ├── dxf_export.py    DXF emitter (ezdxf; combined sheet + per-element split)
│   ├── ifc_export.py    IFC4 emitter (ifcopenshell; storey per element)
│   ├── gui.py           PyQt6 main window, TOML I/O, cloud loader thread
│   ├── canvas.py        QGraphicsView canvases + interactive items
│   └── resources/       bundled title-block SVG + utility .FCMacro files (package data;
│                          single source of truth — see "Exports"/"Print pages" below)
├── tests/              ← pytest suite (geometry/projection/cloud_clean/project/CLI helpers/GUI TOML I/O/
│   │                     layout goldens/DXF readback/exports/GUI export+queue)
│   └── data/           ← layout fixtures + golden .FCMacro files (see test_layout.py)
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
cloud2section export images  project.toml  # copy the raw rendered PNGs as-is (no DXF/macro/IFC/tiling)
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
# Optional georeference of the project origin (Project settings dialog > Site) —
# see "Georeference: LV95 origin, elevation, north orientation" below.
# origin_e         = 2600000.0  # CH1903+/LV95 East of the origin (m)
# origin_n         = 1200000.0  # CH1903+/LV95 North of the origin (m)
# origin_elevation = 456.20     # m ü. M. of project Z=0
# north_deg        = 12.5       # true north, degrees CLOCKWISE from project +Y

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
# drawing_number = 210    # optional: override the auto-assigned drawing number (see below)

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
per-point `source` tag (**uint16**, not uint8 — a scan-group import can carry
up to ~300 clouds, and uint8 silently wraps at 256, misattributing points to
the wrong cloud; found and fixed while building that feature, v0.38.0);
`cli._select_subset` returns the full
arrays uncopied when `clouds is None`, else masks by `source` — so the all-clouds
default keeps the single-resident-set memory profile and only a disabled-cloud
render pays a (small) subset copy. The GUI shows a **Clouds** panel (add/remove)
and a per-section **Render from** checkbox group (`_CloudCheckRow`); all checked =
None = all.

**Auto-derived cloud names use the filename including extension** (e.g.
`scan.laz`), not the stem, everywhere a name is generated from a file (GUI add,
GUI/`project.py` legacy `las_file` synthesis, CLI `init` template) — this is the
identifier used by the panel label, the Render-from checkboxes, and per-section
`clouds = [...]` references, so it must stay consistent everywhere. Explicit
`[[clouds]]` names a user chose are preserved verbatim.

### Scan groups + point-cloud cleaning (cloud_clean.py; v0.38.0)

Batch-imports many terrestrial scan-position files (the real workflow: Leica
Cyclone REGISTER 360 exports each registered/cropped scan position as its
own `.e57`, up to ~300 per project) as one named **group**, with an
optional, off-by-default **cleaning** pass (noise/sensor-artifact and
mirror/glass-reflection-artifact removal) toggled for the whole group and
overridable per individual cloud.

**Schema** (`project.py`): a new `[[cloud_groups]]` table (`name`,
`clean: bool = False`) plus two new optional `[[clouds]]` keys: `group`
(membership tag) and `clean: Optional[bool]` (`None` = inherit the group's
default). `Project.effective_clean(cd)` resolves the tri-state: the cloud's
own override if set, else its group's default, else off. A standalone
cloud (`group` unset — every existing photogrammetry-cloud project is
unaffected) is always off unless explicitly overridden itself. GUI mirror:
`MainWindow._effective_clean(cloud_dict)`, same resolution on the dict
state. **The `clean: None` inherit sentinel must never round-trip to an
explicit `clean = false`** in the TOML (`gui._write_toml` only emits the
key when `cloud.get("clean") is not None`) — writing it unconditionally
would silently pin every group member to "don't clean" the moment the GUI
saves.

**Why classical statistics, not deep learning, and why voxel-grid, not
KD-tree** (both decided through extended back-and-forth, not assumed):
SOTA point-cloud denoising models (PointCleanNet, SSPCN, octree-CNN
upsample-clean) are trained/benchmarked on small-scale synthetic
object-level noise, not 100M+-point architectural surveys with
multi-bounce laser-through-glass artifacts — using one out of domain would
be a gamble, on top of a much heavier dependency (PyTorch/ONNX + model
weights) than this app has ever carried. And even the classical route
initially reached for scipy's `cKDTree` for genuine k-NN search, until a
hard constraint — a 300-station batch must run on a normal laptop in hours,
not days — ruled it out: true k-NN queries at this point scale, ×300,
risks exactly that. The fix is the same **voxel-grid binning** technique
`projection.py` already uses elsewhere in this codebase for
density/neighbor estimation (single O(N) `np.bincount` pass, no tree
construction) — which also means the whole feature needs **no new hard
dependency** at all.

**Algorithm** (`cloud_clean.py`, numpy-only): a fixed `_CLEAN_VOXEL_SIZE_M
= 0.05` grid (auto-doubles past `_MAX_CLEAN_VOXELS`, never hard-fails an
unattended batch), `_box_sum_3d` (separable shift-and-add neighbor sum,
in-place slice addition rather than building full zero-filled shift copies
first — halves the full-size temporary arrays alive at once, which matters
since the grid can still reach tens of millions of cells even under
`_MAX_CLEAN_VOXELS`'s own cap).

**`_MAX_CLEAN_VOXELS` lowered 200M → 25M (v0.40.0 fix for a real crash: a
350-station cleaning batch OOM-killed the whole app).** Grid size scales
with a station's PHYSICAL EXTENT (`n_vox = extent_x/size * extent_y/size *
extent_z/size`), not point count — the per-job RAM budget
(`cli._RAM_GB_PER_JOB_CLEAN`) only ever modeled per-POINT costs, so a
spatially WIDE station (a long hallway, an outdoor courtyard) with an
entirely ordinary point count could build a huge grid regardless of how
sparse or dense its points actually were. Traced to a real station in the
user's crashing project: 59.8 × 36.2 × 7.7 m, only 8.6M points (unremarkable)
— but a 134.6M-voxel grid under the old 200M cap, 1.08 GB for a single
float64 array, and the pipeline builds several such grids (density,
valid-normal-count, one per normal-consistency axis — see below). Measured
fresh-process peak RSS for that one station: 4.2 GB, essentially the whole
`_RAM_GB_PER_JOB_CLEAN` budget by itself. Lowering the cap makes
`_auto_voxel_size` double the edge (0.05 m → 0.10 m for that station, an 8x
smaller grid — cubic) much earlier for a spatially wide station; the same
real station then peaks at 1.78 GB, in line with a normal compact-room
station and comfortably inside budget — confirmed by re-running the user's
full real 347-station batch to completion after the fix (it OOM-crashed
before, at the default `--jobs 0` auto worker count). A typical room-sized
station's grid was never anywhere near either cap, so this is invisible for
the common case — cloud_clean.py's own log(density)/MAD approach already
tolerates the coarser grid this produces for an affected station; the
auto-doubling escape hatch already existed, it just wasn't conservative
enough to catch a real station's shape, only a pathological one.

Robust statistics throughout: **median + MAD, not
mean/std** (skewed by the very outliers being detected) and not IQR (MAD's
50% breakdown point stays reliable even when a whole spatially-localized
cluster, not just scattered points, is corrupted) — per a box-plot/z-score
outlier-removal reference the user found, which independently validated
this as the same technique published literature and Cyclone 3DR's own
non-AI "automatic filters" use, not a corner-cut.

**The general signal's MAD runs on log(density), not raw density — a real
bug found and fixed by testing against an actual building scan, not just
synthetic data.** Raw voxel-neighbor density varies *multiplicatively*
across a real surface (distance-squared falloff, angle of incidence,
reflectivity) even for entirely valid points, so its MAD is wide enough
that `median - k·1.4826·MAD` goes far below zero — the signal silently
never fired at all (confirmed: 0% flagged on a real 4.5M-point room-scale
crop, density median 1342 / MAD 794 at `_MAD_K=3.5`). Log-transforming
density first (always defined — a point always includes itself in its own
neighborhood count, so density ≥ 1) turns that multiplicative spread into
an additive one MAD can actually characterize: the same real crop then
flags a plausible 0.68% of points, and a 37M-point real building-wide scan
flags 0.14% in ~5.6 s. **Residual known limitation**: this assumes a
roughly unimodal population even in log-space — a genuinely bimodal
density distribution (a large minority forming its own coherent
low-density mode, not just scattered noise) could still inflate the MAD
enough to disable the signal for that station. The `_MAX_REMOVED_FRAC`
guardrail catches the opposite failure (too aggressive) but not this one
(too permissive); a real project hitting this needs a real fix (e.g. a
local rather than whole-station MAD), not a workaround.

Four signals, **rejecting a point if ANY fires** (each tuned
conservatively/high-precision, so OR-combining independent specialists
catches structurally distinct artifact types without needing relative-weight
calibration against labeled data that doesn't exist):
1. **General density outlier** (always runs) — the CloudCompare-SOR
   equivalent: abnormally sparse voxel-neighbor count.
2. **Normal-consistency** (only if normals present): a point whose normal
   disagrees with its neighborhood's mean, OR whose neighborhood's own
   averaged-unit-normal length (a standard directional-concentration
   measure — 1.0 = aligned, 0.0 = scattered) is itself too low to trust.
3. **Intensity-anomaly** (only if intensity present): deviates from the
   station's **global** median by more than `_INTENSITY_MAD_K_STRONG` MAD
   units — **unconditionally** — or by more than the weaker
   `_INTENSITY_MAD_K_ISOLATED` **AND** is spatially isolated. Deliberately
   compared against the *global* median, not a local neighborhood mean: a
   tight cluster of ghost/multi-path points (exactly the case this targets)
   tends to share similarly anomalous intensity, so a local-mean comparison
   self-cancels (found as a real bug while testing — a planted
   isolated+anomalous cluster went undetected because each point's
   "neighbors" were the other ghost points, making the cluster look
   internally consistent). **A second, closely related bug found later
   against a real terrestrial scan**: requiring isolation *unconditionally*
   (the original single-threshold design) reproduced the exact same
   self-cancelling shape one level up — a mirror/glass-reflection or
   specular multi-path return is normally a whole coherent cluster (a
   window's worth of ghost returns), not scattered noise, so it is almost
   never "isolated" by voxel-neighbor count either. On a real station this
   left the signal permanently dead (0 points ever flagged) while a genuine
   ~9%-of-scan intensity-saturation spike — consistent with
   retroreflective/specular returns — sat entirely above even the old
   4.0-MAD threshold, invisible end to end. Fixed by splitting into a strong
   unconditional tier plus a weaker isolated-only tier for genuinely small,
   sparse anomalous clusters that don't clear the strong bar.
4. **Row/column range-discontinuity** (structured E57 scans only, per scan
   index — never across a concatenated multi-scan file): a point's range
   from `scan_position` jumps by more than `_RANGE_JUMP_M` relative to its
   4 immediate raster neighbors — the classic "mixed pixel"/edge
   multi-bounce signature. Pure 2D array indexing, no voxel grid — the
   cheapest signal of all.

`_MAX_REMOVED_FRAC = 0.25` guardrail: a station over this is still cleaned
and cached (never blocks an unattended 300-file batch) but emits a loud
`[WARNING]`. `_CLEAN_ALGO_VERSION` is bumped on any constant/algorithm
change, invalidating every cache in one step.

**Normals: a real capability, but field name unverified.** Leica Cyclone
REGISTER 360 can export normals in `.e57` via a **proprietary extension not
part of the base ASTM E57 spec** (confirmed via Register 360's own docs and
`pye57`'s source — `SUPPORTED_POINT_FIELDS` is a hardcoded whitelist of
ASTM-standard names only). `read_e57_station` handles this defensively:
inspects the scan's actual field list (`ScanHeader.point_fields`, the
literal XML element names present) against a short candidate-name list
(e.g. `nor:normalX/Y/Z`, an informal convention confirmed to require its
own registered E57 extension namespace — verified empirically, `libe57`
raises "path name not well formed" without it, which is a WRITER concern
only, not a reader one). **If cleaning is enabled but nothing matches, it
logs the actual field names found** — self-diagnosing, so the user's first
real Leica-normals-exported file makes the true convention obvious instead
of failing silently. Reading a matched field set requires patching
`pye57.e57.SUPPORTED_POINT_FIELDS` at runtime (confirmed: a plain,
patchable module dict) and a custom read path via `E57.make_buffers()` —
`read_scan()`'s public API only exposes fixed `intensity`/`colors`/
`row_column` kwargs, no way to request an extra field. **Normals are
direction vectors — rotate only, never translate** (`header.rotation_matrix
@ n`, no translation): reusing `E57.to_global` (which adds translation)
here would silently corrupt every rotated station's normal field — verified
correct end-to-end against a synthetic E57 built via raw `libe57`
primitives (pye57's own `write_scan_raw()` cannot emit an unlisted/patched
field — confirmed: it only builds prototype nodes for a hardcoded field
set, silently dropping anything else even after `SUPPORTED_POINT_FIELDS` is
patched) with a known 90° rotation + translation, asserting the read-back
normals match a pure rotation and specifically do NOT match a
rotate-and-translate result.

Photogrammetry/LAS clouds get whichever signals their format actually
carries: intensity via laspy's native `intensity` attribute (present in
every point format, simply never read by this app before this feature);
normals via **LAS 1.4 extra dimensions** (confirmed via `laspy 2.7.0`'s
`point_format.extra_dimension_names`), a de facto convention tools like
Metashape/RealityCapture use, checked case-insensitively against a short
candidate list. No row/column signal ever (unstructured) — a bare XYZ+RGB
cloud with neither gets baseline density-MAD filtering only, an explicit,
expected capability floor, not a silent degradation.

**Caching, not recomputed on every load.** `<output_dir>/clean_cache/
<key>.laz` + `<key>.json`, `key` = 16-hex SHA1 of the resolved absolute
source path (not basename — collisions are realistic across many
sibling-folder files). Metadata JSON pins source path/mtime/size +
`_CLEAN_ALGO_VERSION`; `is_cache_valid` checks all four. Cache format:
laspy **point format 3** (confirmed — format 6 has no RGB, 3 does, the
minimal format keeping surface-mode's colour intact); only XYZ+RGB
persisted (intensity/normals/row-col were transient algorithm inputs with
no downstream consumer today). `resolve_effective_clouds(proj)` swaps a
`CloudDef`'s `.path` to its cache file when cleaning is enabled and valid,
else returns it unchanged plus a warning — the **single swap point**,
wired into `run()`'s and `probe()`'s existing `_load_all_clouds(proj.clouds)`
call sites and the GUI's preview-load path, so cleaned data reaches every
consumer with no separate plumbing.

**Trigger: explicit batch action, not the debounce queue.** `cloud2section
clean-clouds <toml> [--only NAME]... [--jobs N] [--force]` — every
effectively-enabled, not-already-validly-cached cloud, via
`ProcessPoolExecutor` (each worker opens its own file independently — no
shared-memory forking trick, unlike `run`'s render jobs). New
`_RAM_GB_PER_JOB_CLEAN = 4.0` budget (cleaning retains its whole per-point
working set for one station at a time — no chunk-and-discard, since the
full-station accept/reject mask must span the file to write the cache;
~60 B/point), feeding `_auto_jobs_for_budget` (the render path's
`_default_auto_jobs` refactored to share this core, parameterized on the
per-job budget instead of hardcoding xray/surface). GUI: **Process > Clean
point clouds…**, modelled on `_run_generate` but its own subprocess
(`_clean_proc`, so a long cleaning batch can never clobber or be clobbered
by a render) with a **determinate** progress bar — parses the CLI's
flushed `▸ cleaning <name> …` marker, emitted in real completion order via
`as_completed` (not submission order — markers must reflect real progress,
unlike `run`'s parallel path, which has no per-job marker at all; cleaning
runs far longer per item and specifically earns the extra bar-driving
plumbing render didn't need). Performance, honestly hedged: read + O(N)
cleaning passes + LAZ cache write (the dominant cost, ~1-3 M pts/s) is
roughly 20-40 s/station: 1.7-3.3 h for 300 stations serial, ~20-60 min with
`ProcessPoolExecutor` parallelism on a typical laptop — **unvalidated
against a real 300-file project**, needs a real measurement.

**GUI surface (reworked v0.39.0 — a `QTreeWidget`, replacing the old flat
list of per-row buttons/combos).** "Add scan group…" button beside the
ordinary "+" (Clouds panel) reuses the already-multi-select
`QFileDialog.getOpenFileNames`, then prompts for a group name (suggested
from `_common_filename_prefix` of the selected files' stems). **Typing an
EXISTING group's exact name grows that group instead of creating a
same-named duplicate** (`_add_cloud_group`, found and fixed during review —
the first version always minted a new `_unique_item_name`-suffixed group
regardless, silently contradicting its own docstring) — lets a group be
built up incrementally across several imports as more scan positions become
available, without disturbing that group's already-set `clean` toggle. An
ungrouped cloud (every existing photogrammetry-cloud project) renders as a
flat top-level leaf, unchanged in spirit from before this feature existed;
a cloud whose `group` dangles (references a group that no longer exists —
e.g. a hand-edited TOML) degrades to the same flat treatment rather than
crashing or vanishing.

A group is a collapsible top-level tree item — folds/expands exactly like
the Sections tree's Plans/Facades/Sections roots — and **double-clicking its
name renames it** (`_on_cloud_tree_double_click`; a plain `QInputDialog`,
same pattern as renaming a facade/section/plan). A group's members are
**populated lazily on first expand**, not eagerly on every
`_rebuild_cloud_panel()` (`_on_cloud_tree_expanded` /
`_cloud_group_populated`) — `_point_count_label` opens each file's header
(real E57 XML-parsing cost, not free), and a ~300-station group would
otherwise mean 300 synchronous reads on the UI thread whether or not the
user ever looks inside that group. `_cloud_expanded_groups` remembers which
groups were open across a rebuild (so toggling a checkbox elsewhere doesn't
re-collapse a group the user had open); a freshly created/grown group is
auto-added to it so the user immediately sees what was just imported.

**No more per-row relink/remove buttons, per-cloud clean combo, or
group-level clean checkbox** — all three are gone from the row widgets
entirely (they also depended on a "🔗" glyph that doesn't render in every
font/platform combination). Instead: right-click ANY selection — a single
cloud, a single group (applies to every member), or a Ctrl/Shift multi-select
of either (`setSelectionMode(ExtendedSelection)`, same as the Sections tree)
— for a `QMenu` with **Re-link…**, a checkable **Clean** (checked when the
selection is effectively clean; see `_effective_clean`), and **Remove**
last. Right-clicking outside the current selection selects just that row
first (`_on_cloud_tree_context_menu`), so the menu never silently acts on a
stale selection.

- **Clean** (`_toggle_clean_selection`) flips to the opposite of "is the
  whole selection currently effectively clean" and applies that target
  uniformly: a cloud row gets an explicit `clean` override; a group row sets
  the group's own `clean` **and resets every member's override to `None`**
  — the group toggle must be authoritative, or a stale per-scan
  `clean=False` could silently exempt a scan from an "enable cleaning for
  the whole group" click.
- **Remove** (`_remove_selection`) generalizes the old single-cloud/
  single-group removal into one confirmation covering the whole selection
  (groups removed together with their members; a lone cloud selected inside
  a group removes just that cloud, group untouched).
- **Re-link…** (`_relink_selection`): a lone individual cloud gets the
  original one-to-one file picker (`_relink_cloud_dialog`). A group or any
  multi-selection instead expands to its member cloud dicts
  (`_rows_to_clouds`) and asks for the new location of the FIRST one only;
  the chosen file's parent folder is then applied to every other selected
  scan by matching **its own existing filename** in that folder — one
  dialog re-points an entire relocated scan-group folder instead of one
  per station. A scan with no matching file in the new folder is left at
  its old path and reported in a summary warning (`missing` list), never
  silently dropped.
- **Multi-select** (`ExtendedSelection`) also lets a batch of scans be
  Ctrl/Shift-selected purely to toggle their cleaning state together,
  independent of group membership.

`_ensure_clouds_present`'s existing batch-confirm-then-relink flow (used
before any cloud read, preview or generation) is unaffected by this
rework — it drives `_relink_cloud` directly, the same helper the tree's
single-cloud Re-link… reuses.

**Cleaning state and missing files are visible directly in the tree, not
only inside the right-click menu.** A third column (`_make_cloud_item`/the
group-header item) shows the literal text `"Clean"` (green) whenever
`_effective_clean(cloud)` is true for a leaf, or `group["clean"]` is true
for a group header — without this, the state of ~300 scans would be
invisible unless the user right-clicked each one to see the checkmark.
**A group header's missing-file red highlight is computed from a cheap
`Path.exists()` stat over every member, independent of whether the group
has been expanded/populated** — deliberately NOT gated behind
`_cloud_group_populated` (that gate exists specifically to avoid the
*expensive* per-file header read `_point_count_label` does; existence
checks are cheap even at ~300 files and skipping them for a collapsed
group would hide exactly the case group re-link exists to fix — a
relocated folder with some files missing).

**One bad file must never abort an unattended ~300-file batch** — found
during review: `clean-clouds` originally let a per-station exception
(corrupt/unreadable file) propagate uncaught, killing the whole batch after
whatever had completed so far. Fixed with the same "warn and keep going"
posture `run()`'s own per-job try/except already applies to render jobs,
in both the sequential and `ProcessPoolExecutor` (`fut.result()`) paths —
verified against a real corrupt-file-in-a-batch case for both.

**Not solved by this feature, stated explicitly**: aggregate render-time
memory for a full 300-station project. `_load_all_clouds` resident-loads
every cloud as float64 XYZ; 300 cropped stations at a plausible 10-20M
points each is 3-6 **billion** points — 70+ GB, an order of magnitude past
this app's documented tested ceiling (~225M points / 32 GB). Cleaning
itself is per-station and bounded; *rendering* a fully-merged 300-station
project is a separate, unsolved problem for a future iteration once a real
project's point-count profile is known.

### Facade slab model

The section **plane** is placed at the wall surface (at the picks). **Facades
are fixed and non-configurable**: always the section-line plane (`w=0`) to full
depth behind it (`w=-∞`), unconditionally:

```
facade plane  →  [full depth behind, unbounded]  →  ...
```

`w_front`/`w_back`/`slab_depth` on a `[[facades]]` entry are accepted for
schema/round-trip compatibility but **completely inert** — `cli._vertical_bounds`'
facade branch reads none of them (this replaced an old asymmetric model with a
1 m front cap; the cap turned out not to matter in practice, and removing the
configurability removed a source of terminology confusion — surface mode's
other levers, `cell_size` and `point_size`/`cloud_point_sizes`, are what
actually matter for image quality).

For **cut sections**, the slab model is unchanged: it sits in the direction of
the cut (the GUI's direction triangle points this way):

```
[w_back depth]  →  cut plane  →  [w_front slab]  →  (the direction you're looking)
 0.0 m (default)                    2.0 m (default)
```

Set `w_back` (or legacy `slab_depth`) to also render some depth behind the
viewer, on the camera side of the cut.

#### Facade vs section: which side is `w_front`?

`cli._vertical_bounds` returns `(w_min, w_max)` in the plane's `w` (normal)
coordinate, where **positive `w` is always the camera/scanner side** (outward
from the wall) — asserted by `geometry.define_vertical_plane` / `test_geometry.py`.

- **Facades**: fixed — always `(w_min, w_max) = (-_INF_DEPTH, 0.0)`, no
  `w_front`/`w_back` concept for rendering at all.
- **Sections**: `w_front` → `-w` (direction of the cut), `w_back` → `+w`
  (behind the viewer, camera side).

Why the split: the GUI's direction triangle (`canvas.py`, `FacadeItem._uvn`)
points at `-w` for both types — "into the cut/view direction" — so the
props-panel labels **"Depth in front"/"Depth behind"** describe `-w`/`+w`
consistently with the triangle. Since sections default to `w_front` holding
nearly all the meaningful content (2 m) and `w_back` holding none (0 m),
"Depth in front" ended up on the triangle's side (`-w`). `canvas.py`'s
`_corners_scene`, `_move_front`/`_move_back`, and the front/back handle
placement in `_rebuild` mirror this (section-only), so the drawn slab always
matches what `cli._vertical_bounds` renders.

**If you ever touch `_vertical_bounds` or the section branch of
`_corners_scene`/`_move_front`/`_move_back` again, change them together** —
this sign convention has needed fixing more than once, and the two are
independent enough that it's easy to update one and forget the other.

### render_mode and point_size

`render_mode` can be set at project level (default `"xray"`) and overridden per section:

- `"xray"` — voxel accumulation + sqrt tone mapping (default for plans and sections)
- `"surface"` — depth-buffer: only the outermost point per pixel is rendered in its
  RGB colour. Default for facades. **Auto-falls back to xray if the cloud has no
  usable RGB data** (all-zero channels — detected via `rgb.max() < 5`).

Three effective modes in practice: xray (plans/sections, greyscale, full depth),
surface RGB (facades with colour scan), xray+cut overlay (sections: xray base +
black thick points at the cut plane).

`point_size` (TOML-only) sets the square (or disk, see `_CIRCLE_THRESHOLD`)
footprint in pixels per point for surface mode. **There is no interior
hole-fill** (removed — see "Why surface-mode facades render slower" below): a
coverage gap not reached by any point's grown footprint renders as a visible
white pinhole; `cell_size` (coarser grid) and `point_size`/`cloud_point_sizes`
(bigger footprint) are the two manual levers to compensate.

**Point growth (`_dilate_points`) MUST stay depth-aware — do not simplify to
"last write wins."** A target pixel may only be grown into when the growing
point is nearer the camera than whatever already occupies it. This was
removed for a performance experiment and caused a real regression: facades
read as see-through into interior rooms (a facade's exterior commonly has
coverage gaps while the interior is scanned more completely, so a
non-depth-aware growth pass lets whichever point ran last in the loop win,
usually the denser interior, regardless of which side of the wall it was on).
It was restored and must not be re-removed. This depth-check is also why
"increase point size until solid" works the same way CloudCompare's own
GPU depth-tested point sprites do.

**Point size: 2px default, manual per-cloud override.** Every point renders at
one uniform default footprint — `point_size` (project/section/plan scalar)
defaults to `1`, a **sentinel** meaning "use `_DEFAULT_SURFACE_POINT_SIZE`"
(`projection.py`, `= 2`) unless a specific cloud has its own
`cloud_point_sizes` entry. **There is deliberately no automatic per-cloud
sizing** — an earlier version auto-derived a different splat size per cloud
by comparing each cloud's own ideal `_auto_cell_size` to the shared grid's, to
make a sparse photogrammetry cloud read as solid when merged with a denser
lidar cloud. This was removed (it made "why is this cloud's splat bigger"
opaque, and still couldn't guarantee solidity for large density mismatches) —
**do not reintroduce automatic per-cloud sizing**; a bigger footprint for a
specific cloud is now always an explicit, manual, visible decision via
`cloud_point_sizes`.

An explicit non-default `point_size` (anything other than `1`) is a
deliberate legacy/manual override and always wins uniformly, bypassing the
per-cloud table entirely. `point_size` has no GUI control any more (native
size is always at least as sharp); it's still a valid TOML key, and
`get_state()` always clears it to `None` on save, so a facade/section only
keeps a non-default `point_size` until its props form is next touched.

```toml
[project]
render_mode = "xray"   # project default

[[facades]]
name        = "sud_roof"
render_mode = "surface"   # override for this facade
# point_size not set: every cloud renders at native size by default
```

#### Per-cloud manual point-size override

`[[facades]]`/`[[sections]]`/`[[plans]]` can carry
`cloud_point_sizes = { cloud_name = pixels, ... }`: a per-cloud manual nudge
that substitutes just that cloud's footprint size, leaving every other
(unmentioned) cloud at native size — for when one specific cloud is genuinely
too sparse over that particular facade/section.

```toml
[[facades]]
name = "west_wall"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = { lidar = 3 }   # nudge just this cloud; "photo" stays native
```

**GUI**: the "Render from" group (`_CloudRenderRow` in `gui.py`) shows one row
per cloud with the render-from checkbox and a plain point-size spin box
(default `1 px` = native; `get_point_sizes()` stores only values above 1). The
size column is hidden while the element's render mode is xray
(`_CloudRenderRow.set_sizes_visible`); the checkbox is hidden at ≤1 cloud; the
whole group hides when neither column has anything to show. Unchecking a
cloud disables (greys) its point-size field without clearing a stored value.

### Ink/paper: transparent + dark-background PNGs (`transparent_background` v0.27.0; `dark_background` v0.35.0)

Two independent project-level booleans (no per-element override — same
category as `padding`), combining into an **ink/paper** model every
renderer shares:

- **`transparent_background`**: opaque background (paper colour) vs. a real
  alpha channel, for viewing in a CAD application's dark theme where an
  opaque background would otherwise show as a stark box.
- **`dark_background`** (v0.35.0): which colour is ink and which is paper.
  `False` (default): dark ink (black) on light paper (white) — the
  light-background convention. `True`: light ink (white) on dark paper
  (black) — for a dark canvas.

Both TOML-level defaults stay `false` (an old/CLI-created project without
either key keeps the original opaque, light-background renders, unaffected
by either feature); **a brand-new GUI project defaults `transparent_background`
to `true`, `dark_background` stays `false`** (`gui._default_state()` — a
deliberate divergence-by-design for `transparent_background` only, same
category as `page_template`'s built-in-template default; `dark_background`
has no such divergence anywhere).

**GUI**: "Generate transparent PNG" and "Generate PNG for dark background"
checkboxes on **Project settings' Settings tab** (`gui.py`'s
`ProjectSettingsDialog._transparent_bg_cb`/`_dark_bg_cb`; see "Project
settings dialog" further down). Like every other field on this dialog both
are staged in `_pending` and only take effect on Save — `_on_save` compares
old vs. new `cell_size`/`transparent_background`/`dark_background` and
enqueues every element for background re-render when any of the three
actually changed, since every already-rendered PNG was produced with the
old pixel values.

**No blending/anti-aliasing anywhere in this rasterizer** was the key fact
that made both features safe to add: every render is a hard per-pixel
choice (xray: one continuous density value per pixel; surface: one winner
point or nothing, `np.where`) — never a compositing result blended against
an assumed background. So converting to alpha, or swapping ink/paper, is a
lossless reinterpretation of the same data, not an approximation; there is
no "antialiased edge fringe" failure mode to worry about.

- **`generate_xray(..., transparent, dark_background)`**: `ink, paper =
  (255, 0) if dark_background else (0, 255)`. Opaque (`transparent=False`,
  mode `'L'`) tone-maps between paper (density 0) and ink (density 1):
  `paper + (ink - paper) * acc_norm` — reduces to the historical
  `(1 - acc_norm) * 255` when light. Transparent (mode `'LA'`) bakes a flat
  `ink` fill into every pixel's grey channel and carries density as alpha
  only — there's no "paper" there, since empty is fully transparent either
  way; whichever ink colour was chosen must match the background the render
  targets, or it's invisible exactly where it's densest.
- **`generate_surface(..., transparent, dark_background)`** → mode `'RGB'`
  or `'RGBA'`. Real captured point colours are never altered (nothing to
  "invert" here — a photo's colour is correct on any background);
  `dark_background` only picks the opaque case's empty-pixel fallback
  colour (black vs. white). Transparent mode is unaffected by
  `dark_background` entirely — an empty pixel there is alpha=0 either way.
- **`overlay_section_cut(..., dark_background)`** — the mark's ink colour
  follows `dark_background` directly, **not** `img.mode` (a transparent
  render's own ink is no longer always white), so the bold cut mark stays
  visible against whichever background the base render targets.
- **`freecad_macro.py`/`dxf_export.py`'s `_decoded_bytes()`** (the CAD
  byte-decode budget, see "Exports" below) needed a real `"LA": 2` bytes/px
  case — before this it fell into the generic 4-bytes/px bucket, which is
  *safe* (over-conservative) but wrong, since `LA` is genuinely 2 bytes/px
  like a mode-correct estimate should be.

**A transparent render's baked-in ink still works on either FreeCAD theme
live, via Shape Appearance colour** — confirmed empirically:
`Image::ImagePlane`'s texture is modulated by the object's
Diffuse/Ambient/Specular/Emissive colour (a GL_MODULATE-style multiply
against the PNG's RGB, alpha untouched), so setting those to black or white
re-tints the image regardless of which ink it baked in, live, no re-render
needed. This is exactly what `ScanArcLightDark` (below) automates — inside
FreeCAD, `dark_background` at render time doesn't even matter, since the
live re-tint overrides whatever ink was baked in. `dark_background` matters
for the cases that macro can't reach: a DXF/IFC export opened in another
CAD (QCAD, LibreCAD, ArchiCAD, …) has no equivalent live re-tint, so the
right ink has to be baked in at render time; likewise an **opaque**
dark-background render (`transparent_background=false,
dark_background=true`) has a real black fill, not a modulatable alpha
channel, so `ScanArcLightDark`'s `_is_tintable_image` gate
(`hasAlphaChannel() and allGray()`) correctly leaves it alone — an opaque
image can't be rescued by colour modulation.

## Bundled ScanArc FreeCAD utility macros (v0.27.0; install UI removed v0.29.0)

Three **standalone** utility macros — fixed scripts a user runs from
FreeCAD's own Macro menu against an already-built document, as opposed to
`freecad_macro.py`'s per-project generated `.FCMacro` — are shipped *inside*
the cloud2section package itself (`cloud2section/resources/*.FCMacro`,
`[tool.setuptools.package-data]` in `pyproject.toml`; confirmed present in a
real built wheel, not just the editable dev install — same bundling pattern
as the built-in SVG title-block template, see "Built-in template" above).
They stay bundled here deliberately — they must remain consistent with the
layers and document structure the generated macro creates (**that
consistency has already broken once**: v0.28.0 shortened the to-print group
label from `"<n> <name> To print"` to `"<n> to print"` — lowercase t — and
`ScanArcExportDXF`'s `_is_toprint_group` still matched only the capital-T
suffix, so every element's traced content silently fell out of the export
as an "unsupported type: DocumentObjectGroup" skip (real report, v0.30.0
fix: the suffix match is now case-insensitive, covering both label
vintages). When touching a label/structure the generated macro emits, grep
the resources macros for it.) Both exporters show a `_ProgressBar`
(QProgressDialog, no cancel, stepped per element/page — v0.30.0) so FreeCAD
no longer looks frozen on big documents:

- **`ScanArcExportPDF.FCMacro`** — combine every TechDraw page in the active
  document into one ordered PDF (was `Templates/ExportAllPagesPDF.FCMacro`).
  Suggested default filename is date-prefixed (v0.28.0):
  `"YYYY-MM-DD <document>.pdf"` next to the open `.FCStd` (or in the user's
  home folder if the document was never saved) — so repeated exports of the
  same project sort chronologically in a file browser instead of silently
  overwriting the previous day's PDF. Still just a suggestion in the save
  dialog; the user can rename it before saving.
- **`ScanArcExportDXF.FCMacro`** — export each element's hand-traced content
  to its own DXF (was `Templates/ExportFloorDXF.FCMacro`). An object whose
  Shape is completely **empty** (null / no vertices — a leftover failed
  Draft operation, e.g. an errored Offset) is skipped with an explicit
  "nothing is missing from the DXF" report message (v0.30.0), distinct from
  the genuinely-invalid-shape skip that points at Part > Check geometry —
  a real project's report showed four such leftovers and read as data loss
  when nothing was actually lost. **Draft::Text export sizing (v0.31.0,
  re-applied after an earlier revert).** The legacy DXF exporter reads a
  text's height off `ViewObject.FontSize` alone (multi-line offset = `FontSize × 1.2`),
  ignoring `ScaleMultiplier` — so annotation-scale-convention texts
  (FontSize = print em ≈ 1.75–3.5 mm, ScaleMultiplier = scale denominator)
  would land ~1–3 mm tall in the DXF with multi-line content visually
  overlapped. `_true_size_texts` (a context manager, applied per-element
  around the `importDXF.export()` call in `_export_element`) temporarily
  multiplies every exported Draft::Text's `FontSize` by its own
  `ScaleMultiplier` (≈140 mm glyphs / 210 mm line gaps at 1:100 —
  objectively correct model-space text) and restores it right after. This
  was tried once before and reverted: FreeCAD's own DXF *importer* re-seeds
  every imported text's ScaleMultiplier from the importing session's
  annotation-scale preference (`view_draft_annotation.py`: `vobj.
  ScaleMultiplier = params.get_param("DefaultAnnoScaleMultiplier")`;
  `addText` sets `FontSize = height × 1.35`), so re-importing into an
  annotation-scaled FreeCAD session shows the text ~19 m tall ("bigger than
  the drawing"). **Re-applied by explicit user decision**: the real target
  for this macro's exports is mainstream CAD software (ArchiCAD,
  Vectorworks, SEMA, AutoCAD), not a FreeCAD round-trip, so
  correct-in-other-CADs now wins over correct-on-FreeCAD-reimport. NOTE for
  verification: headless `freecadcmd` can't drive any of this (no
  ViewObject; exporter falls back to `height = 1`) — use `flatpak run
  --env=QT_QPA_PLATFORM=offscreen --command=freecad …` (may hang on exit;
  files still written).
- **`ScanArcLightDark.FCMacro`** (new) — flips BOTH transparent xray
  renders AND the user's own traced linework layers between light/dark
  ink in one action, since both have the identical invisibility problem on
  the "wrong" background:
  - **Images**: every `Image::ImagePlane` whose source PNG is genuinely
    monochrome + has an alpha channel (i.e. a `transparent_background` xray
    render — checked via `QImage.allGray()` + `hasAlphaChannel()`, so
    real-colour surface-mode facade photos are left alone) gets its Shape
    Appearance (Diffuse/Ambient/Specular/Emissive) set to black or white.
  - **Layers**: the standard `Draft::Layer` set `freecad_macro.py` creates
    (`_STANDARD_LAYERS`: Datum, Line-dashed, Line-thin, Line-thick,
    Line-grey, Annotations) starts out black (Line-grey at `#C0C0C0`) — just
    as invisible on a dark canvas as the image ink would be. **`LineColor`/
    `ShapeColor`/`OverrideLineColorChildren` are `ViewObject` properties on a
    Draft::Layer, not Data properties** (confirmed via FreeCAD's own Python
    console against a real generated document — an assumption here would
    have been wrong, since `obj.LineColor` doesn't exist at all; it's
    `obj.ViewObject.LineColor`), and `LineColor` is a 4-tuple `(r, g, b, a)`,
    not 3. The macro matches each layer's *current* `ViewObject.LineColor`/
    `ShapeColor` against known theme-ink pairs (black↔white, `#C0C0C0`↔
    `#404040` for Line-grey) and only flips a match — a layer the user
    deliberately gave a custom color (e.g. a red "Fill-concrete" layer) is
    left alone, same "don't touch what was never ours" principle as the
    image side. Also sets `ViewObject.OverrideLineColorChildren`/
    `OverrideShapeAppearanceChildren` (if present on that FreeCAD version)
    so the change actually reaches geometry already filed into the layer,
    not just newly drawn content.

  Explicit user choice ("light background" / "dark background" buttons),
  not automatic theme detection — FreeCAD theme-detection APIs aren't stable
  enough across versions to trust blindly, and a wrong silent guess
  (invisible linework) is worse than one click.

`cloud2section/resources/*.FCMacro` is the only copy of each macro on disk —
the old `Templates/` folder (originally symlinks into these same files) was
removed as redundant once the macros were bundled into the package.

**There is no in-app installer any more (removed v0.29.0).** The
File > Macro > Install ScanArc Macros to FreeCAD… menu item and its backing
module `freecad_macros.py` (freecadcmd-based macro-dir discovery,
`flatpak-spawn --host` sandbox escape, `install_macros`) were dropped by
user decision — the feature still didn't work reliably in practice, and the
user prefers installing the macros into FreeCAD's Macro folder by hand when
needed. The Flatpak manifest's `--talk-name=org.freedesktop.Flatpak`
permission existed solely for that discovery path and was removed with it.
Two lessons from the removed code, kept for the next person tempted to
rebuild it: FreeCAD's user macro dir must be queried (`freecadcmd -c
"...getUserMacroDir(True)"`), never guessed (the path is version-specific,
e.g. the Flatpak's `.../FreeCAD/v1-1/Macro` segment changes every release);
and from inside a Flatpak sandbox `shutil.which` never finds host binaries —
every probe must actually run the command on the host via
`flatpak-spawn --host`, which needs that `--talk-name` permission back.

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
The macro finishes by calling `viewTop()` + ViewFit **only on the first run
into a fresh (empty) document** (`_fit_view = not doc.Objects`, captured
before any upserts, v0.29.0) — a re-run updates objects in place and keeps
the user's zoom/position so they can see what changed (user request: the old
unconditional ViewFit threw away the working camera on every re-import).

**Layout in the flat plane — three bands (top view, bottom → top in Y):**
1. **Plans** (Band 1): placed at their real-world XY centre, so the cloud origin
   `(0,0)` maps to FreeCAD `(0,0)`. Multiple floors stacked (toggle visibility).
   Each plan carries its two corner datums.
2. **Section datums + section lines** (Band 2): for each facade/section, its two
   datum crosses plus its **section line** (the P1→P2 pick laid horizontal). All
   section lines sit on one shared centreline; datum crosses spread diagonally
   around it. Columns are spaced by the full datum-cross extent so adjacent
   crosses never overlap.
3. **Section images + Z0 Level line** (Band 3): for each facade/section, the
   rendered image, sitting directly above its Band-2 column (same X anchor
   `fp1_x`). Floor (Z=0) at the bottom, ceiling at the top; the same Y = the
   same real-world elevation across every image. A single **black** `Z0 Level`
   line marks Z=0 across the whole image row.

The two inter-band gaps each use `_GAP_PLAN_MM`. Images are decoupled from their
datums (datums in Band 2, image in Band 3) so the section line never overlaps an
image; they stay in one vertical column so it's clear which image owns which
datum set.

**BIM (Arch) hierarchy.** The macro builds an Arch tree, not plain Draft groups:

```
Site
 └ Building (<project name>)
    ├ 10 Plans      (group, FolderPlans)    → one Level per plan
    ├ 20 Facades    (group, FolderFacades)  → one Level per facade
    ├ 30 Sections   (group, FolderSections) → one Level per section
    └ Layout        (group)                 → one Page per printed element
```

`10 Plans`/`20 Facades`/`30 Sections` (v0.27.1: the `"10"`/`"20"`/`"30"`
prefix is new — mirrors the 100/200/300 per-element drawing-number ranges,
and exists purely so FreeCAD's own alphabetically-sorted "Add to group"
menu/dropdown lists them in that order instead of Facades-Plans-Sections)
are plain `App::DocumentObjectGroup`s (emitted only for types present;
`_FOLDERS` in `freecad_macro.py`). `Layout` (only emitted when
`page_template` is set)
holds every element's `<name> Page` (see "Pages live in a shared Layout group"
below) and is filed under `Building` **last**, so it always sits at the bottom.
Each **element** (plan, facade or section) is an **Arch Level**
(`Arch.makeBuildingPart`) named after the element (`UG`, `EG`, `1. OG`, `FN`,
`AA`, …) — prefixed with a drawing number when `include_layout=True` (e.g.
`104 1. Obergeschoss`; see "Per-element opt-in and plan numbering") — filed
under the group matching its `type`. The global `Z0Line` is filed directly
under `Building` (spans all sections, so sits alongside the type groups
rather than inside any one Level).

**Why a Level (BuildingPart) per element:** double-clicking a Level activates
it as the current container, so any Draft/BIM geometry the user draws
afterwards is filed inside that Level automatically. Plans are flagged IFC
`Building Storey`; facades/sections are generic Levels.

Every Level contains **1 image (or, since v0.33.0, a `<name>Tiles` group of
image tiles for an oversized render — see "Exports" → CAD tiling) + 1 datum
object** (v0.30.0 — the separate `<name> Section Line` object was merged into
the vertical elements' datum compound; see "Datum objects merged into one per
element" below). A datum is
a single object holding **both** Datum A and Datum B as independent black
**crosses** (one horizontal + one vertical line through its centre, each 4 m
long, with its own centre vertex as the snap point); for facades/sections
the same compound also carries the **section line** (the P1→P2 pick laid
horizontal, with snappable endpoint vertices). Plans and facades/sections
use the identical datum representation.

**Naming** (no underscores anywhere — labels use spaces):
- Level label = element name, optionally prefixed with its drawing number
  (e.g. `FW`, `104 Slab OG`). The rendered PNG on disk carries the same
  number prefix in its filename when `page_template` is set (including a
  900+ number for elements with no page at all), so the file and the Level
  label always agree.
- Site label = `Site`; Building label = `project_code` if set, else project
  name (fallback `Building`)
- Image (`Image::ImagePlane`) label = `<name> Image` (suffixed so it never
  collides with its same-named parent Level)
- Datum label = `<name> Datum` (one object: both crosses, plus the section
  line for facades/sections)
- Internal Names of the geometry are alphanumeric, no spaces/underscores
  (`FWImage`, `FWDatum`); the Z=0 line is `Z0Line` / label
  `Z0 Level`. **FreeCAD silently prefixes an internal Name that starts with
  a digit with `_`** (`"1OGDatum"` → stored as `"_1OGDatum"`, verified on
  1.1.1) — every lookup in the generated macro therefore goes through
  `_get_obj(name)`, which falls back to the `_`-mangled form, keeping the
  upserts idempotent for elements named with a leading digit (e.g. a plan
  `1. OG`); before v0.30.0 every re-run duplicated those objects.
  Arch container Names (Site/Building/Levels) are FreeCAD-assigned
  (not controllable), so those objects are upserted by a hidden `C2SKey`
  custom property via `_find_by_key`, which only matches objects carrying an
  `IfcType` property (never the geometry inside a Level) — this is deliberately
  **not** Label matching, because a Level's Label can carry a plan number that
  shifts across reorders. `_find_by_label` (the old Label-matching logic) is
  kept as a one-time migration fallback for documents built by older macro runs.

*Plan Levels:* `Image::ImagePlane` (opaque, non-selectable) + `<name> Datum`
(Datum A at the plan bbox bottom-left outset, Datum B at the top-right outset).

*Facade/section Levels:* `Image::ImagePlane` (Band 3) + `<name> Datum` (Datum
A/B are the plan's Datum A/B world points, rigidly mapped into this section's
frame, Band 2 — plus the section line: the P1→P2 pick laid horizontal on the
Band-2 centreline, from P1 at u=0 to P2 at u=pick length, in the same
compound).

The mapping is the rigid transform that lays the section line horizontal
(`u_hat` → +X, P1 at perp=0). Being rigid, `|A−B|` is identical on the plan and
on the section, so the two datum pairs have the **same separation** and can be
overlaid by rotation. **Geometric guarantee:** `|plan.A − plan.B| =
|section.A − section.B|`, and the rotation that maps `A→A, B→B` is exactly the
angle that levels this section's `u_hat`. So snap-move + snap-rotate aligns
the plan copy precisely.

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
for everything else — so processing one section doesn't shift others (the
layout is computed from ALL images present).

### Macro structure (freecad_macro.py)

Helpers in the generated macro:
- `_get_obj(name)` — `doc.getObject` with a `_`-prefix fallback for
  digit-leading names (see the FreeCAD name-mangling note under "Naming"
  above); ALL generated lookups go through it — never call `doc.getObject`
  directly in emitted code.
- `_Progress` — a `QProgressDialog` (no cancel button; no-op headless or
  without a Qt binding) stepped once per element plus a setup and a final
  recompute step, so FreeCAD no longer looks frozen on big imports
  (v0.30.0). The same pattern (as `_ProgressBar`) lives in
  `ScanArcExportDXF`/`ScanArcExportPDF.FCMacro` for their per-element/page
  export loops. Granularity is between-steps only — a single huge PNG
  texture load still blocks the event loop inside its step.
- `_find_by_key(key)` — find an existing Arch container by its hidden
  `C2SKey` custom property; only matches objects with an `IfcType` property.
- `_find_by_label(label)` — the old Label-matching lookup, migration fallback
  only: adopts (sets `C2SKey` on) a pre-existing document's objects instead
  of duplicating them.
- `_adopt_key(obj, key)` / `_set_str_props(obj, values)` — set the `C2SKey`
  identity property / a batch of metadata fields, preferring an existing
  property of that name over creating a custom one.
- `_upsert_site(label, info)` — `Arch.makeSite`; `info` maps the project
  address onto Site's native `Address`/`PostalCode`/`City`
- `_upsert_building(label, legacy_label, info)` — `Arch.makeBuilding`; `info`
  is reference-only
- `_upsert_level(key, label, legacy_label, storey=False, plan_number=None, plan_name="")`
  — `Arch.makeBuildingPart`; `storey=True` sets IfcType `Building Storey` (plans)
- `_upsert_group(name, label)` — plain `App::DocumentObjectGroup`
- `_upsert_plane(name, label, filepath, cx, cy, cz, xsize, ysize)` — image plane (flat, no rotation)
- `_upsert_datum_pair(name, label, ax, ay, bx, by, cz, arm_mm, north_deg=None,
  section_line=None)` — both Datum A and Datum B as black crosses (2 lines
  each, each 2·arm_mm long) + their own centre vertex, in a single object;
  `section_line=(x1, y1, x2, y2)` (facades/sections) bakes the section line
  into the same compound, `north_deg` (plans) the origin north symbol
- `_upsert_line(name, label, x1, y1, x2, y2, cz, color, width)` — coloured
  line (Z0 Level line and the plans' section tick-marks)
- `_upsert_draft_view(name, page, source_group, scale)` — a
  `TechDraw::DrawViewDraft` on the page, `Source=source_group`
- `_nest(parent, *children)` — file children into a group-like parent via
  `addObject`, falling back to `Arch.addComponents`. Container placements are
  left at identity so the flat layout is preserved.

The macro's `import Arch` is wrapped in try/except: if the BIM workbench is
unavailable it prints an error and the Arch upserts become no-ops (geometry
still imports).

`_ident(name)` (generator side) strips a name to alphanumerics for FreeCAD-safe
internal object Names.

Layout constants in `freecad_macro.py` (generator side, not in generated code):
- `_Z_FLAT_MM = -100.0` — Z elevation of all images
- `_Z_LINE_LIFT_MM = 1.0` — the Z0 Level line sits at `_Z_FLAT_MM + 1` (it
  crosses every image, so it must be ABOVE the opaque image planes or FreeCAD
  hides it; datums/section lines never overlap an image and stay at
  `_Z_FLAT_MM`)
- `_CROSS_OFFSET_MM = 800.0` — gap from plan/image bbox edge to datum centre
- `_GAP_BETWEEN_MM = 1000.0` — horizontal gap between adjacent facade/section
  columns (full datum-cross extent so crosses never overlap)
- `_GAP_PLAN_MM = 3000.0` — vertical gap between each band
- `_DATUM_ARM_MM = 2000.0` — half-length of each datum cross line (→ 4 m lines)

**All four spacing constants scale with project size.** At generation time
`generate_macro` computes `char_size` = the largest content dimension (plan
bbox extents + every image's width/height, in mm) and
`scale = char_size / _REF_SIZE_MM` (clamped to `_MIN_SCALE = 0.15`); the four
constants above are then multiplied by `scale` — calibrated for a project
~`_REF_SIZE_MM = 30000` mm (30 m) across (scale = 1), so a small room renders
compact while a large site spreads out proportionally. The datum-cross arm is
the scaled value, baked into the generated `_upsert_datum` default so plan and
section crosses share it (preserving the `|A−B|` separation guarantee).

## FreeCAD drawing workflow

1. **Run macro** — all images appear flat in top view at Z=-10cm
2. **Work in Top view** (View → Standard Views → Top, or numpad 2)
3. **Double-click the element's Level (BuildingPart)** in the model tree
   (activates it — shown bold). It lives under `Building > Plans/Facades/Sections`.
4. Draw with Draft/BIM tools → objects are filed inside that Level at Z=0
5. **Double-click document root** when done (deactivates the Level)

The ImagePlane has `Selectable = False` — it is click-through in the viewport.
Use the model tree to hide/show it (Space key).

Heights align across all facades and sections: the Y coordinate in the flat layout
equals real-world Z (plus a constant offset common to all elements). Draw a
horizontal reference line at any window/slab height and it will cross all facades
and sections at the correct elevation.

## Exports: layout.py + DXF + IFC + macro

**`layout.py` is the single source of the flat-layout geometry.**
`compute_layout(meta)` / `load_layout(sections.json)` turn the rendered-image
metadata into a `Layout` of frozen placement primitives (all mm):
`ElementLayout(name, kind, image: ImagePlacement, datum_a/b: DatumCross,
section_line: LinePrim|None)` in sections.json order, plus `z0_line` and the
scaled datum `arm`. The band math and layout constants live here, re-exported
by `freecad_macro` for back-compat.

**Sticky layout anchors (v0.29.0) — the world→sheet mapping is pinned once
computed, in sections.json's top-level `"layout"` key.** A re-rendered image
routinely comes back with different extents (deeper slab, cell-size change,
sub-mm float drift), and a from-scratch layout derives its `scale`, band
zeros and cumulative column X positions from those extents — so a single
re-render could move content the user had already traced over in FreeCAD
(real report: extending one section's depth shifted its image so the Z0 line
no longer crossed it at Z=0, breaking the drawn linework's alignment). The
first `load_layout(path, persist=True)` — every real CLI export path: `run`'s
macro, `export macro/dxf/ifc` — writes the computed anchors back into
sections.json: `scale`, `plan_datums` (the shared corner positions),
`datum_zero_y`/`image_zero` (band zeros), and `columns` (per-element
`"<kind>:<name>" → {x, right}`). Stored anchors always win over fresh
computation, so after the first export **nothing already placed can ever
move**: a re-rendered image grows/shrinks around its fixed column anchor and
the fixed `image_zero` (its bottom edge = `image_zero + v_min·1000` still
maps Z=0 correctly), and only genuinely *new* elements get placed — appended
to the right of every existing column. Deleted elements' columns are
deliberately kept (their FreeCAD objects are still in the user's document
until deleted by hand; a re-added same-name element gets its old spot back);
a rename patches the column key (`gui._try_rename_metadata_only`); `run`
carries the key through its wholesale sections.json rewrite. Consequences,
all accepted in favour of never moving traced-over content: an image that
grows can close the gap to its neighbour, and reordering elements no longer
re-flows existing columns (only new elements follow list order). The escape
hatch is deleting the `"layout"` key from sections.json — the next export
re-flows the whole sheet from scratch (and FreeCAD objects then move
accordingly). A meta without the key computes exactly as before the key
existed, which is what keeps the golden fixtures valid; the default
`load_layout(path)`/`generate_macro(...)` never write (tests run against
read-only fixtures).

Three emitters consume a `Layout`:

- **`freecad_macro.render_macro(layout, warnings=None)`** — the .FCMacro
  text (`generate_macro` = `load_layout` + `render_macro`). Output is pinned
  **byte-for-byte** by golden files in `tests/data/` (fixtures +
  `golden*.FCMacro`, `tests/test_layout.py`) — the golden fixtures' image
  paths are deliberately nonexistent, matching how `compute_image_tiles`
  passes that case through unchanged. Regenerate goldens ONLY for a
  deliberate, reviewed macro-template/layout change — never to make a
  refactor pass.
- **CAD tiling (v0.33.0, `layout.compute_image_tiles`, shared by all three
  exporters below; user-toggleable via `tile_big_png` since v0.34.0, renamed
  "Create tiles for PNG" and opt-in default-off since v0.35.0) — a lossless
  alternative to the default lossy single-sidecar downsample.**
  Two independent CAD-compatibility ceilings apply to every rendered PNG: a
  decoded-byte allocation ceiling (`_CAD_DECODE_BUDGET` = 96 MB — Qt-based
  CADs, QCAD/LibreCAD, silently refuse a raster image past this; verified
  with a headless QCAD probe) and a GPU-texture pixel-*area* ceiling
  (`_CAD_TEXTURE_PIXEL_BUDGET` = 8000×8000 px — `Image::ImagePlane` is
  **GPU-textured**, Coin3D/OpenInventor `SoTexture2`, a fundamentally
  different pipeline from `dxf_export`'s QCAD/LibreCAD consumer, which
  rasterizes via plain QPainter/QImage; independent of colour mode/
  bytes-per-pixel, so a greyscale render can sail past the byte budget while
  still exceeding this one — real project data, v0.26.2, showed two
  greyscale plan renders at ~74–80 Mpx come back as blank/white rectangles
  in FreeCAD while four other renders at 53–62 Mpx displayed fine, a clean
  split at ~8192×8192 px). An image exceeding either ceiling used to be
  handled by LANCZOS-downsampling it into a single shared `<name>_cadview.png`
  sidecar — genuinely lossy: a facade traced at survey resolution lost that
  resolution the moment it crossed either budget (a real, common case: a
  facade over roughly 10–40 m at typical 2–5 mm/px cell sizes already
  crosses one of these budgets).

  **Opt in to lossless tiling with `tile_big_png = true`:**
  `compute_image_tiles` crops the full-resolution PNG (by pixel index, never
  resampled) into a grid of **fixed `_CAD_TILE_SIZE_MM` = 5×5 m real-world
  tiles** — a predictable, human-meaningful grid deliberately **not** sized
  to just clear the budget (an earlier ceiling-derived-size design was
  rejected in favour of this) — writing `<stem>_cadtile_r{row}_c{col}.png`
  sidecars (mtime-cached, same convention as the old sidecar). Each returned
  `ImageTile` carries its own `name`/`label`/`filepath`/`cx,cy,cz`/
  `xsize,ysize`/`px_w,px_h`; the common case (image already fits both
  budgets, or the source file is missing/unreadable) returns a
  **single-entry list identical to the whole-image placement** — same name,
  same everything — so every consumer's untiled path is byte-for-byte
  unchanged from before this feature existed. A tile that still exceeds a
  budget at the fixed 5 m size (only reachable with an unusually fine manual
  `cell_size`, e.g. sub-2mm in RGBA surface mode) is emitted anyway with a
  warning rather than further subdivided — **the tile size is fixed by
  design, never auto-subdivided to chase the budget.**
  `generate_macro`/`render_macro`/`write_dxf`/`write_dxf_split`/`write_ifc`
  all return these tiling warnings (`list[str]`), printed by the relevant
  `cli.py` call sites as `[WARNING] …` to stderr.

  **Real-world confirmed** (user report, v0.34.0): tiled PNGs display
  correctly at full resolution in FreeCAD, QCAD **and** LibreCAD. The one
  accepted tradeoff is that dragging many small `Image::ImagePlane`/IMAGE/
  quad objects around a CAD viewport is noticeably slower than dragging one
  big one — which is exactly why the feature is **opt-in, not the
  default**: `[project] tile_big_png = true` (default `false`, project-
  level only, GUI: Project settings > Settings tab "Create tiles for PNG"
  checkbox — renamed from "Tile big PNG" and flipped from default-on to
  default-off in v0.35.0, by user decision, in favour of fewer/faster-to-
  drag objects as the out-of-the-box behaviour) opts an oversized render
  into `compute_image_tiles`'s lossless tile grid instead of
  `_downsample_whole_tile`'s single-sidecar LANCZOS downsample.
  `compute_image_tiles(img, warnings, tile=...)`'s own `tile` argument
  still defaults `True` at the function level (unit tests exercise it
  directly) — only the **project-level fallback** in each exporter defaults
  to `False`: `getattr(proj, "tile_big_png", False)`, so `proj=None` keeps
  the (lossy-downsample) default — no branching needed anywhere else, since
  both modes return the identical `list[ImageTile]` shape. Toggling the
  setting sweeps the *other* mode's sidecar(s) (`_sweep_stale_tiles`/
  `_sweep_stale_cadview`), so switching back and forth never leaves both
  kinds of sidecar on disk at once. Unlike `cell_size`/`transparent_background`/
  `dark_background`, toggling `tile_big_png` needs **no re-render** — it
  only changes how an already-rendered PNG is referenced at export time, so
  `ProjectSettingsDialog` (see further down) doesn't enqueue anything for
  it, just marks the project dirty.

  **`_sweep_stale_tiles` keeps the grid on disk matching the current
  render.** A re-render under the same name can change how many tiles an
  element needs (a coarser/finer `cell_size`, a resized slab, or dropping
  back under budget entirely) — `compute_image_tiles` deletes any
  `<stem>_cadtile_r*_c*.png` sidecar not in the current grid every time it's
  called (safe to call from all three exporters independently within one
  export session: the grid is a pure function of the element's own
  placement + source pixel size, so every consumer computes the identical
  current set and the sweep is idempotent). This mirrors, on disk, the same
  cleanup `_upsert_image_tiles` already does to FreeCAD *objects* on a
  shrinking/vanishing tile grid (see below) — without it, dropped tiles
  would linger as harmless but permanent orphans, the same failure class
  the old fixed-name `_cadview.png` sidecar already tolerated.

  **FreeCAD macro consumption:** the per-element call site emits
  `_upsert_image_tiles(base_name, base_label, tiles)` — a runtime helper
  (defined in the generated macro's own header, alongside `_upsert_plane`)
  that either upserts a single `Image::ImagePlane` (untiled case, identical
  to the pre-tiling object) or files one `Image::ImagePlane` per tile into a
  new `<base_name>Tiles` `App::DocumentObjectGroup`, both idempotent across
  re-runs — including when a re-run's tile count differs from the last
  (an element's extent or `cell_size` can change which side of a budget it
  falls on): switching tiled→untiled removes the leftover tile group,
  untiled→tiled removes the leftover single image, and a shrinking tile grid
  removes exactly the tiles the new grid no longer needs (`_expected_names`,
  which also accounts for FreeCAD's digit-leading-Name mangling — see
  `_get_obj`). Verified headless (freecadcmd, FreeCAD 1.1.1): fresh tiled
  creation, same-tile-count double-run (zero new objects), tiled→untiled,
  and a shrinking grid (stale tiles removed, no orphans) all confirmed
  against a real `.FCStd`.
  `cli._unlink_render_artifacts`/`gui._drop_render_metadata` (and the
  rename/renumber paths) sweep `<stem>_cadtile_r*_c*.png` plus the pre-tiling
  legacy `_cadview.png`/`_fcview.png`/`_dxfview.png` names, so sidecars
  written by an older install don't become permanent orphans.
  A missing/unreadable source PNG is left completely alone here —
  `_upsert_plane` reports that at macro-execution time inside FreeCAD itself.
- **`dxf_export.write_dxf(layout, dxf_path, proj=None)`** — the combined sheet: DXF
  R2010, `$INSUNITS=4` (mm), one layer per element + a `Z0` layer. Images are
  `IMAGE`/`IMAGEDEF` entities referencing the PNGs **relative to the DXF
  file**; insert point is each tile's bottom-left (see CAD tiling above — an
  oversized render emits several IMAGE/IMAGEDEF pairs per element instead of
  one, all sharing that element's DXF layer). Datum crosses = 2 LINEs + a
  POINT; everything flat at **z=0** (the macro's Z=−100 mm is a FreeCAD-only
  stacking trick). Missing PNGs/tiles warn but still write the reference.
  `PIL.Image.MAX_IMAGE_PIXELS` is disabled in `layout.py` (our renders
  routinely exceed PIL's decompression-bomb limit). FreeCAD's own DXF
  *importer* ignores IMAGE entities entirely — inherent to FreeCAD; use the
  macro for FreeCAD.
- **`dxf_export.write_dxf_split(layout, out_dir)`** — one DXF per element
  next to the PNGs, image referenced by **basename only** (matches
  PointCab's per-slice exports). Verticals are in element-local coordinates —
  P1 at X=0, real-world Z=0 at Y=0 with a local `Z0` line (the element's sheet
  anchor `(anchor_x, anchor_y) = (fp1_x, image_zero)` is stored on
  `ElementLayout` for this translation). Plans keep real-world XY, no Z0
  line. `export dxf` writes sheet + split by default; `--no-split` opts out.
  **Filename carries the drawing number (v0.28.0):** each split file's name
  is derived from its own rendered PNG's basename stem
  (`Path(el.image.filepath).stem`, sanitized) rather than the bare element
  name — so a numbered project (`page_template` set) writes e.g.
  `"202 Südfassade.dxf"`, matching that element's Level label in the
  FreeCAD macro and its PNG filename; an unnumbered project (no
  `page_template`) is unaffected, since the PNG stem there already equals
  the plain element name.
- **`ifc_export.write_ifc(layout, ifc_path)`** — IFC4 via **ifcopenshell**
  (core dep; written directly — the FreeCAD 1.1 Flatpak ships only a disabled
  IfcOpenShell stub, so routing through freecadcmd was rejected). Hierarchy
  mirrors the macro: IfcProject → IfcSite "Site" → IfcBuilding (project name)
  → one **IfcBuildingStorey per element** (`Description` carries the kind),
  Z0 Level at building level. Each storey holds one or more textured image
  quads (IfcBuildingElementProxy + IfcTriangulatedFaceSet + IfcImageTexture —
  an oversized render emits several quads per storey instead of one, see CAD
  tiling above; the common case is a single quad) and IfcAnnotation
  polylines for datum crosses / section line. The IfcSurfaceStyle carries
  both an `IfcSurfaceStyleRendering` (white, opaque — without it the quad
  stays untextured grey in implementations that build material from the
  rendering entry) and the `IfcSurfaceStyleWithTextures`. Texture rendering
  is viewer-dependent (Bonsai/BlenderBIM renders it; many viewers only show
  the quad(s)), so each storey also gets an IfcDocumentReference — **always
  to the original full-resolution PNG, never a tile crop**, so full quality
  stays reachable via this reference even when the quads themselves were
  split. Length unit = mm; all geometry flat at z=0. Output passes
  `ifcopenshell.validate` with zero errors.

**A headless-FreeCAD `.FCStd` export existed for a few versions and was
removed:** the `.FCMacro` already gets any FreeCAD user to a ready-to-trace
document in one Macro > Execute, so the second, one-shot-snapshot artifact
(plus its `flatpak-spawn --host` sandbox permission) was redundant
maintenance surface. If a user wants an actual `.FCStd`, they open the macro
in FreeCAD and Save As.

**CLI**: `cloud2section export dxf|ifc|macro <toml> [-o out]`. All are pure
transforms of the existing `sections.json` (no cloud access) and error
helpfully if it doesn't exist yet. Defaults land at the project root as
`<Project>.dxf` / `.FCMacro` (`proj.name.replace(" ", "_")`, same
rule as `run`'s macro).

**`cloud2section export images <toml> [-o out_dir]` (v0.33.0)** — a fourth,
deliberately dumb export: copies every rendered full-resolution PNG
(`sections.json`'s own `filepath`s, i.e. the pre-tiling originals) as-is into
a folder (default `<Project>_images/` next to the TOML) — **no DXF, no
macro, no IFC, no tiling/placement at all**. For a workflow that just wants
the raw renders themselves (e.g. handing them to a tool that does its own
placement), always at full resolution, unlike the other three exports which
reference (and, for an oversized render, lossless-tile) these same files. A
missing source PNG is skipped with a `[WARNING]`, same convention as the
other exports.

**GUI**: **File → Export** submenu: Export DXF… / Export IFC… / Export
FreeCAD Macro / Export Images…. `_run_export(kind)` saves the project, then
`_ensure_ready_for_export` computes staleness (`_stale_export_names`: names
missing from sections.json, PNG files missing on disk, or in the background
queue's dirty/inflight sets) and offers to render first — the export is
chained behind that foreground render via `_pending_export` in
`_on_proc_done`, so exports never use silently-stale images. Exports run on a
dedicated `_export_proc` QProcess; DXF/IFC get an overwrite-confirmation
dialog (macro and images never prompt — regenerating the macro is the status
quo of every run, and an images export only ever adds/overwrites individual
files inside its folder); all four only use the status bar. Unlike the
idempotent macro, DXF/IFC/images are one-shot snapshots — re-export after
changes.

## Print pages (TechDraw)

Every element (plan, facade, section) can additionally get its own
**TechDraw page** in the generated macro, bound to an A3-landscape SVG
title-block template with its editable text fields filled in — the
company's own `cloud2section/resources/ScanArc_Template_A3.svg` is the
reference template, bundled into the package itself (see "Built-in template"
below). This is opt-in and fully backward compatible: a project that
doesn't set `page_template` gets byte-identical per-element macro output to
before this feature existed.

**TOML fields** (all optional, all under `[project]`; see the schema above):
`page_template` (path to the SVG template, relative to the TOML, **or** the
sentinel `"<built-in>"` — its presence is what turns page generation on at
all), `project_code` (3-letter
code; short Building BIM object label + first field of the composite
drawing-number text), `project_title`, `building_name`, `project_street`,
`project_town`, `owner_name`, `owner_address1`, `owner_address2`, `plan_type`
(one of `project.PLAN_TYPES`), `drawn_by`, `drawn_date` (`"DD/MM/YYYY"`
display string), `scale` (one of `project.SCALE_OPTIONS`, default
`"1:100"`). Threaded through `project.Project` → `cli.py`'s two
`generate_macro(...)` call sites (`run`, `export macro`) →
`freecad_macro.generate_macro`/`render_macro`'s optional `proj` parameter.

**Per-element `include_layout`** — a plain bool on `SectionDef`/`PlanDef`,
default `False` — is the separate opt-in that gates whether *this* element
gets a page at all; `page_template` alone is not sufficient. **Upgrading an
existing project that already had `page_template` set generates zero pages**
until `include_layout` is explicitly checked per element (GUI: "Include
layout" checkbox in each Facade/Section/Plan's props panel).

**Built-in template (`page_template = "<built-in>"`, v0.26.2).** The ScanArc
title-block SVG is shipped inside the package itself
(`cloud2section/resources/ScanArc_Template_A3.svg`, packaged via
`[tool.setuptools.package-data]` in `pyproject.toml` — confirmed present in a
real built wheel, not just the editable dev install) — a project doesn't
have to link an external file at all. `project.BUILTIN_TEMPLATE_SENTINEL` is the literal
string `"<built-in>"`; `load_project` special-cases it to
`project.bundled_template_path()` (via `importlib.resources`) instead of
resolving it against the TOML folder. The GUI's Project Settings dialog has a
**"Use built-in"** button next to **Browse…** that writes the sentinel into
`page_template` directly (`_on_use_builtin_template`, `gui.py`). **Default
for new GUI projects (v0.28.0):** `gui._default_state()`'s `page_template`
is `BUILTIN_TEMPLATE_SENTINEL`, not blank — File > New project starts
already wired to the built-in template (equivalent to one click of "Use
built-in"), so an element only needs its own "Include layout" checkbox
before it gets a printed page; nothing further to configure in the common
case. This does mean drawing-number filenames (see "Per-element opt-in and
plan numbering" below) apply from project creation, even before any element
opts into a layout — every rendered PNG gets a numbered filename (the 900+
shelf range) rather than a plain name, by the same existing design that
already numbers every render once *any* `page_template` is set. CLI
`cloud2section init` is unaffected — a fresh CLI-created TOML still omits
`page_template` entirely (fully backward compatible, unnumbered filenames)
unless the user adds it by hand. Because the
sentinel re-resolves fresh from whatever cloud2section version is currently
installed, it needs no per-machine `path_remap.json` entry the way an
external template path would — the template travels with the app, not the
project. Everything downstream (`derive_page_templates`, the `_plan`/`_elev`
variant SVGs written into the project's own sections folder) is unaffected —
the bundled path is only ever *read* at generation time, never embedded as a
path that has to remain valid on another machine. A project that wants a
genuinely custom template still sets a real TOML-relative path, unchanged.

**`project_title`/`building_name` are deliberately independent of
`proj.name`.** `proj.name`/`state["project"]["name"]` is the file-facing
identifier (TOML base name, macro filename, Arch Building label — labelled
"File name:" in `ProjectInfoDialog`); `project_title`/`building_name` are
what gets printed on the title block and can differ freely from the file name.

**GUI**: `ProjectInfoDialog` (**Window → Project Information**) is read-only
— file name, TOML path, output folder, cell size, render mode, counts,
clouds. All title-block/print-template fields, plus (v0.34.0) the
project-wide rendering options, live in their own
**`ProjectSettingsDialog`** (**File → Project settings…**, renamed from
"Title Block Info"/"Title block info…" in v0.34.0 — the class itself was
called `TitleBlockDialog` before that rename). `QLineEdit` fields stage on
`editingFinished`; combos stage on `currentTextChanged`; the date field
stages on `dateChanged`. **Edits are staged, not committed live**: every
field handler writes into `self._pending` (a shallow copy of
`state["project"]`, reset by `refresh()` each time the dialog opens); a
`Save`/`Cancel` button box is the only way pending edits reach the main
window — `Save` merges `_pending` into main state and marks dirty; `Cancel`
(or closing any other way) discards `_pending` untouched. Fields live on a
**`QTabWidget`** (v0.24.0 — the stacked group boxes had outgrown the dialog),
tabs **Project**, **Owner**, **Site** (LV95 origin E/N, elevation m ü. M.,
north degrees — see "Georeference" below), **Drawing** (drawn by, date, type
of plan, scale, template SVG), **Settings** (v0.34.0 — Cell size, Generate
transparent PNG, Create tiles for PNG; moved here from the Clouds panel,
where they used to apply live/instantly with no Cancel — see their own
sections above; Generate PNG for dark background added v0.35.0).
`_on_save` specifically compares old vs. new `cell_size`/
`transparent_background`/`dark_background` and enqueues every element for
background re-render only when any of the three actually changed (mirrors
the pre-move live handlers' behavior, just deferred to Save); `tile_big_png`
never triggers a re-render (export-time-only setting). The Cell size combo is the one
exception to the "sync back into `_pending` on refresh" rule every other
field follows — see its own note in `ProjectSettingsDialog.refresh()` (it
only ever displays the *closest* preset, so writing that back would
silently coerce a legacy/hand-edited non-preset value merely by opening the
dialog).

**Smart paste on the Site tab** (v0.24.0, altitude in v0.26.0): the
E/N/elevation line edits have NO Qt validator — the commit handler
(`_on_origin_changed`) parses instead, via the pure helpers
`_parse_lv95_coords`/`_parse_meters` (module-level in gui.py). Pasting an
`"E N"` pair or `"E N altitude"` triple into ANY of the three fields fills
every field the paste carries — `"2802006.9 1132282.5"`,
`"2'759'473.91, 1'190'848.12"` and `"2753295.017,1179893.654,797.223"` all
work (apostrophe variants U+0027/U+2019/backtick stripped; numbers are
assigned by LV95 magnitude, E ≈ 2.4–2.9 M vs N ≈ 1.0–1.4 M in any order,
the leftover small number is the altitude; nothing LV95-shaped falls back
to positional E-N-altitude). Elevation accepts a trailing unit (`"593.4m"`,
`"593.4 m ü. M."`); the elevation field only treats a paste as a full
coordinate set when it carries both an E and an N (anything less stays
elevation-only, so plain numbers never jump fields). A single number stays
in the field it was typed into; unparseable text clears to unset.

**What ends up on the SVG template.** `freecad:editable="FieldName"`
attributes on twelve of the template's `<text>` elements (plus an
`xmlns:freecad` declaration on the root `<svg>`), matched against the FreeCAD
TechDraw scripting API (`TechDraw::DrawSVGTemplate.EditableTexts`, an
`App::PropertyMap`; verified against FreeCAD's own production template, not
just the wiki):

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
| "Plan Nr. XXX 3 100 EG S A3 1:50" | `PlanNr`              | `f"{project_code} {number} {name} A3 {scale}"` |

Left untouched (no `freecad:editable`, static): the "Bauherr" caption, the
whole ScanArc company block, "Grösse ISO A3" (the PaperSize component of
`PlanNr` is hardcoded `"A3"` in Python — the template only ever ships at A3).
`freecad:autofill` is deliberately **not** used — `EditableTexts` is set
directly and deterministically at generation time since the macro runs
unattended.

**Scale is user-selectable, not estimated.** `proj.scale`, one of
`project.SCALE_OPTIONS = ("1:100", "1:50")` (default `"1:100"`), set via a
**Scale** `QComboBox` in the Project Settings dialog. Drives both the title-block
`Scale` EditableText (verbatim) and the DraftView's numeric `Scale` via
`_scale_denominator(proj.scale)` (parses `"1:N"` to `N`, `1/N` for the
FreeCAD property) — the same parsed value feeds both, so they can't diverge.
`_DEFAULT_SCALE = "1:100"` is the fallback when `proj` is `None` or unset.
(An earlier version tried to *estimate* scale from image size —
`_suggest_scale` — but the real print scale can only be known once the
DraftView exists in FreeCAD, so the estimate was never more than a guess;
removed entirely in favour of the explicit dropdown.)

**Per-element macro objects** (only emitted when `page_template` is set AND
that element's `include_layout=True`), nested inside that element's Level: a
`<name> To print` `App::DocumentObjectGroup` — labelled `"<number> to print"`
(v0.28.0, e.g. `"203 to print"`; simplified from the earlier `"<number>
<name> To print"`, e.g. `"203 Ostfassade To print"` — the element name is
redundant here since the group already sits inside that element's own,
name-carrying Level, so the shorter form reads better in the tree). `number`
is always set within this block (`include_layout=True` guarantees a
100/200/300-range number — see "Per-element opt-in and plan numbering"
below), so there is no name-only fallback here, unlike the Level's own label.
The group starts **empty** — deliberately *not* auto-populated from the render. The user drafts/traces the
drawing by hand over the rendered PNG and files their own Draft/Sketch
content into this group; the macro's job is only to get a filled-in
title-block page — with a live view of that group already on it — ready and
waiting. **This group is the one and only page-related object still inside
the Level** — the Page itself lives in the shared `Layout` group (below).

A `<name> Page` `TechDraw::DrawPage` + `<name> Page Template`
`TechDraw::DrawSVGTemplate` (`_upsert_page`) round out the picture: get-or-
create by internal name, `Template.Template` set to the resolved absolute
template path, `EditableTexts` refreshed every run. **The Page's `Label` is
set to the composite `PlanNr` string** (not `"<name> Page"`) so FreeCAD's own
File → Export PDF dialog suggests that name — there is no automated
CLI/freecadcmd PDF export. **`PlanNr`'s `":"` is replaced with `"-"`** (a raw
colon is invalid in exported PDF filenames on most platforms, and only the
scale segment ever contains one, e.g. `"1:100"` → `"1-100"`). The standalone
`Scale` EditableText field keeps the normal colon form — it isn't used as a
filename.

**A `<name> DraftView` `TechDraw::DrawViewDraft`** is added to the page,
`Source=<name> To print` (a **single** `App::PropertyLink`, NOT a list —
assigning a list raises a `TypeError` that a surrounding try/except can
silently swallow, skipping every statement after it in the same try block;
confirmed empirically by inspecting a real `.FCStd` where this bug left the
view completely disconnected: `Source=""`, `Scale=1.0`, `Views` empty),
`Scale=1/_scale_denominator(proj.scale)`. Because the "To print" group starts
empty, the view starts empty too — it fills in live as the user files
content into that group.

**`DrawViewDraft.X`/`.Y` are absolute page coordinates, not page-centre-relative
offsets, and MUST be set AFTER `page.addView(view)`.** A `TechDraw::DrawPage`'s
coordinate origin is its bottom-left corner (A3 landscape = 420×297 mm); page
centre is `(210, 148.5)`. Current values: `X=180.0` (3 cm left of centre, to
clear the title block on the page's right edge), `Y=150.0`. Both must be set
**after** `page.addView(view)` — `addView` re-centres a freshly-added view on
the page as TechDraw's own default auto-placement, which runs after any
earlier `view.X =`/`view.Y =` assignment and silently overwrites it; setting
them last makes the assignment stick. (Two real regressions were traced to
getting these wrong: an earlier version assumed `X=0`/`Y=0` meant page
centre, putting the view flush against the left edge; a later fix set `X`/`Y`
correctly but *before* `addView`, so it was clobbered right back to page
centre by the auto-placement.)

## Georeference: LV95 origin, elevation, north orientation (v0.23.0)

Four optional `[project]` fields (see schema above) describe where the
project origin (the Z=0 door threshold set in Cyclone) sits in the real
world: `origin_e`/`origin_n` (CH1903+/LV95, metres), `origin_elevation`
(m ü. M.), and `north_deg` — azimuth of true north measured **CLOCKWISE from
project +Y** (careful: FreeCAD rotations and IFC conventions are CCW; every
consumer below derives its own sign from this one definition). Recommended
way to obtain north_deg: a facade pick gives a wall's project-coordinate
azimuth; read the same wall's true azimuth off map.geo.admin.ch; north_deg =
the difference. **Stored only, never printed as text** on the title block
(user decision) — the GUI edits them in `ProjectSettingsDialog`'s **Site** group
box (E/N/elevation are blank-able QLineEdits with a QDoubleValidator, blank
= unset = key omitted from the TOML; North is a 0–360° spin box, only
written when non-zero).

Consumers, all reading the same four `Project` fields:

- **FreeCAD macro** (`render_macro`): `Site.Elevation` (mm),
  `Site.Declination` (degrees), and — when both E and N are set —
  `Site.Latitude`/`Site.Longitude` (WGS84 decimal degrees, converted
  host-side via `project.lv95_to_wgs84`, the shared swisstopo approximation
  the IFC exporter also uses) are emitted as standalone guarded lines
  *only when set* — the `_upsert_site` signature is unchanged, so a
  `proj=None` run stays byte-identical to the pinned goldens. `OriginE`/
  `OriginN` ride along in the site info dict as reference-only string props
  (`_set_str_props` policy, write-only decoration).
- **IFC** (`ifc_export._georeference`, when any field is set):
  `IfcMapConversion` + `IfcProjectedCRS "EPSG:2056"` on the model context —
  Eastings/Northings/OrthogonalHeight in map **metres** (`MapUnit` = metre,
  `Scale = 0.001` converts the file's local mm), `XAxisAbscissa/Ordinate =
  (cos θ, sin θ)`; context `TrueNorth = (sin θ, cos θ)` (θ = north_deg; check
  θ=90°: north along local +X). `IfcSite.RefElevation` is in project units
  (**mm**); `RefLatitude/RefLongitude` come from `project.lv95_to_wgs84` (swisstopo
  approximation formulas, ~1 m accurate — only for viewers that don't read
  the MapConversion). `write_ifc(layout, ifc_path, proj=None)` — cli passes
  `proj`; `proj=None` keeps the previous ungeoreferenced output, and the
  extra metre unit is NOT added to the project's unit assignment (length
  unit stays mm). Output still passes `ifcopenshell.validate` clean.
- **Plan-datum north symbol** — every plan's `<name> Datum` compound also
  carries a north arrow at the project origin, rotated by `north_deg` (see
  "Datum objects merged into one per element" below).
- **Origin/altitude annotations (v0.31.0, user request)** — two
  `Draft::Text` annotations derived from the same fields, emitted by BOTH
  the FreeCAD macro and `dxf_export` (as MTEXT), with the strings formatted
  once in `project.origin_text_lines(proj)` / `project.z0_altitude_text(proj)`
  so the two outputs can't drift:
  - next to each plan's north symbol: `E 2'753'295.02` / `N 1'179'893.65` /
    `600 m ü. M.` (one line per set field; no object at all when none set);
  - above the Z0 Level line's left end: `+/- 0.00 = 600 m ü. M.` (only when
    `origin_elevation` is set).
  In the macro they are C2SKey-keyed `Draft::Text` objects
  (`<base>OriginText` filed inside the plan's Level; `Z0Text` under
  Building; both on the Datum layer, `_upsert_text` accepts a list for
  multi-line) — "part of" the datum/Z0 objects in lifecycle terms: created,
  updated, and `_remove_by_key`-deleted together with their source fields
  (real text can't live inside a `Part::Feature` compound shape, so
  sibling-object-with-shared-lifecycle is the closest FreeCAD allows).
  `ScanArcExportDXF.FCMacro` appends the `Z0Text` object (found by C2SKey)
  to every element's export alongside the Z0 line; plan origin texts ride
  along automatically as Level children. Sized at HALF the section letter
  tags' em (user request): `_ANNOTATION_FONT_MM = 1.75` mm print em = 5 pt
  (175 mm displayed at 1:100), passed as `tag_h` to `_upsert_text` for
  these calls only; `dxf_export._TEXT_EM_PRINT_MM` carries the same 1.75.
  Placement constants (`_ORIGIN_TEXT_X_MM/_Y_MM = 400/250`,
  `_Z0_TEXT_LIFT_MM = 150`) follow the section-tag empirical-fit
  convention and are duplicated as literals in `dxf_export.py` (kept in
  sync by hand). Verified headless end-to-end:
  macro double-run idempotent; the exported per-element DXFs carry the
  TEXT payloads.
- **Print-page north sign** — see the next section.

## Per-page SVG template variants: north sign + scale bars (v0.23.0)

The title-block template carries three special groups the company template
already ships: `id="NorthSign"` (needle wires `Wire001`/`Wire002` + an "N"
text) and `id="Block_Scale_bar_50"` / `id="Block_Scale_bar_100"`.
TechDraw's `DrawSVGTemplate` can only substitute `EditableTexts` — it cannot
show/hide/rotate groups per page — so `generate_macro` derives **two
project-specific sidecar SVGs** via `template_svg.derive_page_templates()`
into the sections folder (`<stem>_plan.svg` / `<stem>_elev.svg`), and each
element's `_upsert_page` references the variant matching its kind
(`render_macro(..., template_variants=...)`; plan pages → `_plan`, facades/
sections → `_elev`). The source template is never modified; variants are
overwritten every generation and resolved through the same `_resolve_path`
per-machine remap as everything else.

- **North sign**: kept only on the plan variant, rotated by `north_deg`
  about the center of the needle-wires bbox (computed in the group's local
  frame by parsing the wires' `d` paths through their `matrix()` transforms;
  the "N" label deliberately swings around the tip). SVG `rotate()` is
  clockwise on the y-down canvas = clockwise on paper, so `north_deg` is
  used directly, appended to the group's existing `transform`. `north_deg=0`
  appends nothing. The `_elev` variant removes the group entirely.
- **Scale bar**: on BOTH variants, only the bar matching `proj.scale`
  survives; the other is removed (user decision: bar on every page).
- **Robustness**: namespaces found in the file are re-registered before
  parsing so the `freecad:editable` attributes survive re-serialization
  (Inkscape's duplicate `svg:` prefix for the SVG namespace is skipped so
  elements keep the default prefix). A missing/unparseable template passes
  the original path through unchanged for both kinds + a warning (same
  convention as `_prepare_image`); a template missing one of the three ids
  degrades gracefully (that manipulation is skipped, with a warning). All
  warnings flow through `generate_macro`'s return value to the CLI's
  `[WARNING]` output.

## Page background image + Print Frame: REMOVED (v0.24.0)

From v0.9-ish to v0.23 each print page also carried the element's rendered
PNG as a `TechDraw::DrawViewImage` (`<name> Page Image`) under the
DraftView's linework, plus a light-grey `<name> Print Frame` rectangle
inside "To print" whose job was pinning the DraftView's content bbox so the
overlay stayed aligned. **Both are gone by user decision** — pages hold only
the title block and the live DraftView of "To print". `render_macro` emits
`_remove_obj('<base>PageImage')` / `_remove_obj('<base>PrintFrame')` per
page element, so re-running the macro against a document built by an older
version deletes the legacy objects instead of orphaning them.

Empirically verified FreeCAD-1.1 TechDraw facts that still matter (all
confirmed via offscreen `exportPageAsSvg` measurement, kept for the next
person touching pages):

- **`DrawViewDraft` centres its rendered CONTENT BBOX at the view's
  `X`/`Y`** — world coordinates are not anchored; the view re-centres as
  content grows. (This was why the Print Frame existed; with no background
  image to stay aligned with, re-centring is harmless.)
- **A page paints its Views in `page.Views` list order** (no stacking
  property exists in 1.1), and `removeView`+`addView` re-appends —
  `_upsert_draft_view` still ALWAYS remove+re-adds its view.
- `DrawViewDraft` renders **hidden** source-group children — Visibility is
  ignored on the page. `Image::ImagePlane` can never appear on a page
  (Draft's `get_svg` has no raster branch — dropping a PNG into "To print"
  shows nothing).
- `DrawViewImage` (if ever reintroduced) renders the bitmap at
  `(pixels × Scale) / 10` mm; `Width`/`Height` do NOT resize the bitmap.

`ScanArcExportPDF.FCMacro` no longer asks about background
images: it silently hides any leftover `DrawViewImage` (old documents) for
the export and restores their Visibility after. Likewise
`ScanArcExportDXF.FCMacro` no longer prompts about including the
`Image::ImagePlane` — it is always excluded (it has no exportable Shape, so
the DXF could only ever contain an empty no-op entry).

## Pages live in a shared "Layout" group, not inside Levels

Every element's `<name> Page` (+ Template, + DraftView) files into one shared
`App::DocumentObjectGroup` named `Layout`, directly under `Building` — **not**
inside any Level. Only the `<name> To print` group (where the user's own
hand-drafted content goes) stays inside the Level; everything else
page-related lives in `Layout`. `_layout` is created once, early enough to be
in scope for every element's loop iteration, but its own `_nest(_building,
_layout)` call is deferred to the very **end** of `render_macro` (after the
Z0 Level line's) — since a `Group`'s FreeCAD-tree position is determined by
*when* it's added to its parent's `Group` array, this makes `Layout` land at
the bottom of `Building`'s children regardless of how many pages it holds.
Emitted only when `page_template` is set.

## Per-element opt-in and plan numbering

Getting a print page is opt-in per element via `include_layout` (see "Print
pages" above) — an excluded element still gets its normal image/datum/Level
(fully traceable), just no title-block page or plan number.

**Numbering**: plans start at 100, facades at 200, sections at 300, assigned
sequentially in **list order** (`proj.plans`/`facades`/`sections` — the same
order as the TOML arrays and the GUI tree), skipping any element with
`include_layout=False` (excluded elements consume no layout number — see the
900+ range below). `project.compute_drawing_numbers` computes this **fresh on
every call, never persisted** — so reordering elements and re-running the
macro is what updates all the numbers; there is no stored number to go stale.
The number becomes the Level's displayed `Label` prefix (`f"{number}
{name}"`) and the second field of the `PlanNr` composite text — but **never**
the `PlanName` EditableText, which always stays the bare element name.

`project.compute_drawing_numbers(proj)` is the single source used both to
label Levels in the macro and to name the rendered PNGs in `cli.py` — one
number per element, no drift possible between "what the Level says" and
"what the file is called." It assigns the 100/200/300 numbers for
`include_layout=True` elements, **plus** a single shared 900+ range for every
other element (facade → section → plan order, matching `cli.py`'s render-job
order) — so an element without a print page still gets a distinct, stable
filename number instead of a bare `name.png`, without polluting the
100/200/300 sequences or appearing on any Level label/`PlanNr`.

**Manual override (`drawing_number`, TOML-only, no GUI control).** A
`SectionDef`/`PlanDef` can set `drawing_number = N` to use that number
verbatim instead of the next auto-assigned one — for a project that wants
its own numbering convention (e.g. a per-floor block like 110/111/112
instead of the flat 100/101/102 sequence). `compute_drawing_numbers_from_lists`
uses the override wherever it's set (both the 100/200/300 sequences and the
900+ shelf) and **only advances the auto counter for elements left on
auto** — so one element's override never shifts any other element's
auto-assigned number. There is deliberately no hierarchy/grouping concept
in the app itself (no per-floor or per-room modeling) and no collision
checking against auto-assigned or other overridden numbers — picking a
consistent, non-colliding scheme is entirely the project author's
responsibility, same as choosing element names. The GUI round-trips the
field (loads it into state, writes it back to TOML) but has no widget to
edit it — set it by hand in the TOML.

In `cli.py`'s `run()`, `numbers = compute_drawing_numbers(proj) if
proj.page_template else None` — filenames are only numbered when there's a
template to number them *for*. Each render job's `file_stem` becomes `f"{n}
{name}"` when numbering is on, else falls back to plain `name`. Since
`sections.json`'s `filepath` is whatever `png_path` was actually written to,
the macro/DXF/IFC exporters pick up the numbered filename automatically —
no separate update needed. Numbers are recomputed fresh from the current TOML
on every `run` (including partial `--only`), so a re-rendered element always
gets its current number.

**Renaming an element preserves its numbered filename's prefix.**
`_try_rename_metadata_only` in `gui.py` reads the existing filename's stem
and swaps only the name portion (`"204 nord" → "204 north"`) — a pure rename
never changes an element's position, so its number is unchanged. Falls back
to a full discard+enqueue re-render if the on-disk name doesn't match either
the plain or `"{prefix} {name}"` shape.

**Reordering auto-renumbers cached PNG filenames, metadata-only (v0.23.0).**
Dragging an element to a new tree position (or toggling `include_layout`)
changes what number `compute_drawing_numbers` assigns — a number change never
changes pixels, so `gui._renumber_metadata_only()` renames each mismatched
cached PNG on disk, patches its `sections.json` `filepath`, and re-sorts the
`images` array to the new project order (before v0.29.0's sticky layout
anchors, flat-layout band positions followed sections.json order at export
time; now only *new* elements do — pinned columns stay put), with zero
re-rendering. Called
from `_on_tree_reordered`, the props include_layout commit, and `_load_file`
(a TOML reordered outside the app self-heals on open). Numbering comes from
`project.compute_drawing_numbers_from_lists` (the dict-friendly core
`compute_drawing_numbers` now delegates to — the GUI calls it with its state
dicts directly). Guards mirror `_try_rename_metadata_only`: while a
background batch or foreground run is in flight it touches nothing (racing
the run's own sections.json write is unsafe) — `_bg_on_done`/`_on_proc_done`
re-invoke it after the run so a mid-run reorder still converges. An entry it
can't fix (PNG missing, target filename taken) is `_bg_enqueue`d for a
normal re-render instead. Two backstops close the remaining cracks:
`_stale_export_names` also flags a filename whose number prefix doesn't
match (so exports never ship a mislabeled file), and `cli.py`'s
`_reconcile_numbered_filenames` does the same rename-and-patch for
carried-over entries on every `run --only` merge (pure-CLI users +
background batches).

**Idempotent Level/Building lookup uses `C2SKey`, not Label matching** —
because a Level's Label can carry a plan number that shifts across reorders,
keeping Label-matching would have meant every renumber-triggered relabel
silently created a **duplicate** Level, orphaning whatever the user had
traced inside the old one. `_find_by_label` (fallback) adopts a
pre-`C2SKey` document's existing objects in place on first encounter, so
older documents self-heal instead of duplicating.

**Metadata prefers existing BIM fields over custom ones.**
`_set_str_props(obj, values)` sets each entry onto whatever property with
that name already exists on `obj`, only creating a new custom
`App::PropertyString` when nothing already fits (verified against a real
generated `.FCStd`'s `Document.xml`):
- **Site** gets the project address on its native fields: `project_street` →
  `Site.Address`; `project_town` → split by `_split_postal_city` into
  `Site.PostalCode` + `Site.City` (the leading token is treated as a postal
  code only if it contains a digit — `"Beta town"` must not split into
  postal code `"Beta"` + city `"town"`).
- **Building** keeps `BuildingName` on its own native property. Everything
  else with no Building-level equivalent (`ProjectCode`, `ProjectTitle`,
  `OwnerName`, `OwnerAddress1/2`, `PlanType`, `DrawnBy`, `DrawnDate`) becomes
  a custom property.
- All of this is **write-only decoration, not a data source**: the title
  block's `EditableTexts` are always computed straight from `proj`/the
  element's own name at generation time — never read back from these BIM
  properties. Renaming a Level's Label or editing Site's Address by hand in
  FreeCAD does not propagate back into cloud2section; cloud2section remains
  the single source of truth (a deliberate choice over FreeCAD-native
  expression binding, which would make the title block fragile across
  FreeCAD versions).

## Building label uses the project code

The Arch **Building** object's `Label` is `proj.project_code` when set,
falling back to `layout.project` (the `proj.name`-derived string) when blank.
`project_code` (3 letters, uppercased in the GUI) keeps the FreeCAD tree
label short; it is not used anywhere in exported filenames.

## Datum objects merged into one per element

Each plan/facade/section's Datum A and Datum B are ONE object, `<name>
Datum`, via `_upsert_datum_pair`: a single `Part::Feature` whose `Shape` is a
`Part.Compound` of both crosses (4 lines + 2 vertices). Both centre vertices
remain independently snappable — required by the "Move Datum A → Rotate
around Datum B" plan-to-section alignment workflow and the `|A-B|` separation
invariant. `layout.py`'s `ElementLayout.datum_a`/`datum_b` fields are
unchanged; only the FreeCAD-macro emission collapses them — DXF/IFC exporters
still consume the two points separately. **Migration note**: re-running the
macro against an `.FCStd` built by an older version creates the new `<name>
Datum` object but leaves the old `<name> Datum A`/`<name> Datum B` pair
orphaned — delete the old pair once, by hand, after upgrading.

**Facade/section datums also carry the section line (v0.30.0, user
request)** — `_upsert_datum_pair`'s `section_line=(x1, y1, x2, y2)` kwarg
(verticals only, same XY band-2 coordinates the standalone object used, z =
the compound's own `cz`) bakes the P1→P2 pick line plus two snappable
endpoint vertices into the same compound, so every Level holds exactly one
reference object beside its image, matching plans. The standalone `<name>
Section Line` object is no longer emitted; the macro emits
`_remove_obj('<base>SectionLine')` per vertical element, so re-running
against an older document deletes the legacy object automatically (same
convention as the PageImage/PrintFrame cleanups — no hand-deletion needed,
unlike the original Datum A/B merge above). Tradeoff, accepted: the section
line now renders at the datum object's uniform LineWidth 2 instead of its
old width 3. `layout.py` still produces `ElementLayout.section_line`
unchanged (DXF/IFC exporters and the sheet layout consume it as before);
only the macro emission folds it into the datum call. Verified headless
(freecadcmd, FreeCAD 1.1.1): vertical datum = 5 edges (2 crosses + line),
double-run adds zero objects.

**Plan datums additionally carry a north symbol at the project origin** —
`_upsert_datum_pair`'s `north_deg` kwarg (emitted for plans only, `0.0` when
the title block's Site north angle is unset; `None` = no symbol for
facades/sections) bakes `_north_symbol` shapes into the same compound: a
100 mm-radius ring around a snappable centre vertex at (0, 0) plus a needle
(500 mm shaft + 2 barbs), all within a 500×500 mm box, rotated so the needle
points at true north (`Shape.rotate` about +Z by `-north_deg` — FreeCAD is
CCW-positive, `north_deg` clockwise from +Y). Plans keep real-world XY in
the flat layout, so the origin is FreeCAD (0, 0) on every plan: the centre
vertex is the rotation point for orienting a duplicated plan Level to north
(Draft Rotate around it until the needle points up). The symbol sits at
`_Z_FLAT_MM + _Z_LINE_LIFT_MM` (the `{z_lift}` header substitution) — the
origin usually lies ON the opaque plan image, same lift trick as the Z0
line. Macro-only, like the datum merge: `layout.py` and the DXF/IFC
exporters are untouched.

## Standard Draft::Layer set

Every generated macro run also creates (get-or-create by Label, idempotent)
six `Draft::Layer` objects, unconditionally — regardless of `page_template`:
`Datum`, `Line-dashed`, `Line-thin`, `Line-thick`, `Line-grey`, `Annotations`
(`freecad_macro._STANDARD_LAYERS`, black except `Line-grey` at `#C0C0C0`,
`Line-thick` at 6 px vs. 2 px for the others, `Line-dashed`'s `DrawStyle` set
to `Dashed`). These exist so that DXF export (see the standalone
`ScanArcExportDXF.FCMacro` below) maps objects to real named DXF
layers instead of one random layer per object on import into another CAD —
FreeCAD's own DXF exporter reads `Draft::Layer` group membership, not line
style, to decide an object's DXF layer.

The four `Line-*` layers and `Annotations` (same kind of empty user layer,
for text/dimension content rather than linework) are created empty — they're
for the user to file their own hand-traced content into as they draw
(FreeCAD's "Move to layer" tree action), already carrying the right
color/width/style so content drawn while one is active previews correctly. (Until v0.24.0 the auto-generated
`<name> Print Frame` was filed onto **Line-grey** — that object no longer
exists; see "Page background image + Print Frame: REMOVED".)
`Datum` is different: cloud2section
auto-assigns its own reference geometry to it at generation time — every
datum cross, section line, the shared `Z0Line`, and a floor plan's own
section tick-marks/letter-tags are moved onto `Datum` right after being
created/upserted (`_assign_layer`, `Draft::Layer.Proxy.addObject`) — these
carry no drawing-style meaning of their own, so they're grouped by identity
rather than by line width. `_upsert_layer`/`_draft_type`/`_find_layer`/
`_assign_layer` are the generated-macro helpers behind this; `Draft.make_layer`
has no controllable internal object Name (same limitation `_upsert_site`/
`_upsert_building`/`_upsert_level` work around with `C2SKey`), but a layer's
Label here is a fixed constant, never renumbered like a Level's, so a plain
Label lookup is enough.

### Detecting a Level (BuildingPart) by `Proxy.Type`, not `TypeId`

**On current FreeCAD (verified against the installed 1.1.1 `Arch.py`/
`ArchBuildingPart.py`), `Arch.makeBuildingPart()` creates the object as
`App::GeometryPython`, never the legacy `Arch::BuildingPart` TypeId** — the
real type only shows up as `obj.Proxy.Type == "BuildingPart"`
(`ArchBuildingPart.BuildingPart.__init__` sets `self.Type = "BuildingPart"`).
This bit `ScanArcExportDXF.FCMacro`'s `_iter_floor_levels`, which
filtered on `o.TypeId == "Arch::BuildingPart"` and so always found zero
floors on current FreeCAD, even against a document cloud2section's own
generated macro built correctly (Levels present, `IfcType` genuinely set to
`"Building Storey"` on every plan). Fixed via `_is_building_part(obj)`,
which checks `Proxy.Type` first and falls back to the legacy TypeId string —
the same TypeId-vs-`Proxy.Type` gap `_draft_type()` already worked around
for `Draft::Layer` in the same file. **If any other script (this repo's or a
one-off macro) ever needs to find a Level/BuildingPart/Building/Site object
by type, check `Proxy.Type`/module, not `TypeId`** — `freecad_macro.py`'s own
`_find_by_key`/`_find_by_label` never had this bug because they key off
`C2SKey`/`hasattr(o, "IfcType")` instead of TypeId.

## Background render queue

A few seconds after a facade/section/plan is drawn or edited, its PNG is
re-rendered in the background so images are (mostly) ready at export time.

- **Enqueue**: every section-level change site calls `_bg_enqueue(name)` —
  drawing/editing a facade/plan, canvas geometry/plan changes, props changes
  (discards the pre-rename name), direction reversal, rename (old name
  discarded); delete only discards. Identity = the unique item `name`.
  `_mark_dirty` itself is NOT hooked (also fires for cloud/project edits and
  undo restores) — undo/redo is an accepted gap; the export staleness check
  still catches missing names.
- **Rename is metadata-only when possible**: a pure rename doesn't need to
  touch any pixels, and the PNG filename is derived from the element's name.
  `_rename_item` tries `_try_rename_metadata_only` first: if `sections.json`
  has a valid entry+PNG for the old name and the new name doesn't collide,
  it renames the PNG on disk and patches just the `name`/`filepath` keys in
  place — plus the element's pinned `"<kind>:<name>"` key in
  `layout.columns` (v0.29.0 sticky anchors, see "Exports"), without which a
  renamed element would be treated as new at the next export and jump to the
  end of the sheet. Falls back to discard+enqueue re-render otherwise (no
  saved project, no sections.json, no matching entry, name collision, or
  in-flight batch for either name). (Pre-v0.29.0 this optimization was also
  what kept a rename from shifting layout columns; the sticky anchors now
  guarantee that independently.)
- **On-load staleness check**: `_load_file` enqueues every name in
  `_stale_export_names()`, so a freshly opened project converges to fully
  rendered without a manual Process run. Staleness compares geometry too
  (`_geometry_matches`: state p1/p2 vs sections.json p1_xy/p2_xy for
  verticals, z_bottom/z_top for plans) — catches TOMLs edited outside the
  app and the undo/redo gap. **Tolerance is 1e-4 m (0.1 mm), deliberately
  NOT tighter**: renders read geometry from the TOML, which `_write_toml`
  stores at 4 decimals, while a freshly canvas-drawn element keeps full
  float precision in memory (up to 5e-5 apart) — the old 1e-6 made every
  freshly drawn element permanently "stale", so each export prompted a
  pointless full re-render that could never converge (real v0.23 bug:
  "Process all, then Export macro still says 5 images out of date").
- **Debounce + batch**: `_bg_timer` (single-shot, 3000 ms) fires
  `_bg_maybe_start`, batching ALL dirty names into one background `run
  <shadow> --no-macro --only n1 --only n2 …` QProcess. Further edits
  accumulate while it runs; on success the next batch starts immediately.
  The status bar shows the batch (`Rendering in background: …`) and then a
  per-job `Background render: <name> (i/N)…` — the CLI's sequential loop
  echoes a flushed `  ▸ rendering <name> …` marker per job that
  `_bg_on_output` parses (`_bg_progress` counter, reset per batch).
- **Shadow TOML**: the batch renders from `.{stem}.autogen.toml` written next
  to the real TOML (same folder → relative paths resolve identically). The
  user's file is only written on explicit save. `--no-macro` skips
  `generate_macro`, so no export artifact ever reflects unsaved state. The
  shadow is deleted on shutdown and gitignored (`.*.autogen.toml`).
- **Guards** (skip silently, never a dialog from a timer; dirty survives):
  unsaved project, CloudLoader running, foreground run in progress, export
  running, batch already running, no clouds/missing cloud files, no valid
  names. **Transient guards self-heal** (v0.24.0): skipping on a
  still-running loader/foreground/export/batch re-arms `_bg_timer`, and the
  completion handlers (`_on_load_ready`/`_on_load_error`/`_on_proc_done`/
  `_bg_on_done`/`_on_export_done`) all kick `_bg_maybe_start` directly —
  before this, elements drawn during the (non-modal, possibly minutes-long)
  preview load sat dirty forever with nothing retrying once the loader
  finished (real v0.23 bug: "new elements never auto-render"). Persistent
  guards (no TOML / no clouds) do not re-arm; they retry on the next
  enqueue / save anyway.
- **Failure**: nonzero exit or FailedToStart moves inflight names to
  `_bg_failed` (status bar points at the Log; **no auto-retry**, avoids
  render loops) until one of them is edited again.
- **Coexistence**: the UI stays fully live during background rendering. A
  foreground Process run cancels+requeues the background batch first;
  `_on_proc_done` clears dirty/failed for names the run covered and resumes
  the queue. Cloud add/remove/relink cancel+requeue; project close/open/new
  call full shutdown+cleanup.
  **`_run_launch_dirty` snapshot (race-condition fix):** the UI staying live
  during a foreground run means an edit can land after the run's images were
  computed from a saved snapshot but before `_on_proc_done` fires (e.g.
  changing a facade's per-cloud point size mid-"Process all"). The old code
  unconditionally cleared every name the run covered from `_bg_dirty`,
  discarding that edit's own re-render request even though the just-finished
  run never saw it (reported bug: a point-size change silently not
  triggering a recalculation). `_run_generate` now snapshots
  `self._run_launch_dirty = set(self._bg_dirty)` right after `_save()`, and
  `_on_proc_done` intersects that snapshot with the run's own covered names
  before subtracting from `_bg_dirty`/`_bg_failed` — a mid-run edit to a name
  outside the snapshot stays dirty and the queue picks it up next batch.
- **Outdated PNGs are deleted, not orphaned** (v0.26.0 — before this,
  renames/deletes left old-named PNGs on disk forever). Three cooperating
  mechanisms, all restricted to `.png` files directly inside the output dir:
  - `cli._cleanup_replaced_pngs` (every `run`, before the new sections.json
    is written): deletes files the previous sections.json referenced that
    the new image list no longer does, plus their `_cadtile_r*_c*.png` tile
    sidecars (`_unlink_render_artifacts`, deliberately duplicated in gui.py —
    also sweeps the pre-v0.33.0 `_cadview`/`_fcview`/`_dxfview` legacy names).
  - `gui._drop_render_metadata(sec_type, name)`: element delete and the
    rename fallback (re-render path) remove the entry + PNG + sidecars
    immediately, so a deleted element also disappears from exports without
    waiting for a run. Skips while a batch/foreground run is in flight
    (racing its sections.json write is unsafe) — the CLI cleanup catches
    those after that run. `_delete_selected_items` also calls
    `_renumber_metadata_only()` afterwards, since removing a numbered
    element shifts every later drawing number.
  - The metadata-only rename/renumber paths (`_try_rename_metadata_only`,
    `_renumber_metadata_only`, `cli._reconcile_numbered_filenames`) delete
    the old-stem CAD sidecars after renaming the base PNG (sidecars
    regenerate on demand at the next export).
  Files that were never referenced by any sections.json (pre-v0.26 leftovers)
  are not touched — clean those once by hand.
- **Foreground Process also skips the macro**: Process all/selected always
  adds `--no-macro` too, same as the background batch. The `.FCMacro` is only
  ever (re)written by the explicit Export → Export FreeCAD Macro action (or
  bare CLI `run` without `--no-macro`) — this decouples "render images" from
  "touch the macro a FreeCAD session might have open."
- **Quit confirmation while rendering**: `closeEvent` asks "Quit anyway and
  interrupt it?" before the usual unsaved-changes prompt whenever a
  foreground or background subprocess is actually running.
- **Cancel kills the whole process GROUP, not just the direct child**
  (v0.28.0 fix — real report: "cancel doesn't really cancel, more images
  appear after clicking cancel"). `cloud2section run --jobs 0` ("Process
  all") forks a `ProcessPoolExecutor` of worker processes — real OS children
  of the spawned `python -m cloud2section run` process, not of the GUI. A
  plain `QProcess.kill()` only SIGKILLs that one direct child; empirically
  confirmed a QProcess-spawned child shares the GUI's OWN process group by
  default (no new group for free), so `os.killpg()` on it would kill the GUI
  too — an already-forked worker was simply orphaned and kept rendering to
  completion, writing its PNG well after Cancel. Fix, verified end-to-end
  with a real fork+kill test: `gui._spawn_env()` sets
  `CLOUD2SECTION_GUI_SUBPROCESS=1` on every subprocess the GUI spawns (the
  foreground `_proc`, the background queue's `_bg_proc`, and `_export_proc`);
  `__main__.py` sees that env var and calls `os.setsid()` before running,
  making the process (and everything it later forks) the leader of a NEW
  process group distinct from the GUI's; `gui._kill_process_tree(proc)`
  (used by both `_cancel_generate` and `_bg_cancel`) then
  `os.killpg(proc.processId(), SIGKILL)`s that whole group instead of just
  `proc.kill()`. A plain terminal `python -m cloud2section run` never sets
  the env var, so interactive Ctrl+C is unaffected (`setsid()` would
  otherwise detach the process from the terminal's own process group,
  breaking that).

## Per-machine path remap

The `.FCMacro` embeds **absolute** paths for element images and (when
`page_template` is set) the print-page title-block SVG, resolved at
generation time (the `__file__`-relative approach was tried and abandoned —
FreeCAD Flatpak resolves `__file__` to its sandbox Macro dir, not the actual
project folder). That's a problem whenever the baked-in root no longer
matches reality on the machine running the macro — the same project folder
reached under a different root (server share vs. Syncthing copy vs.
external-drive copy), or the folder renamed/moved on the same machine.

**Fix**: `_upsert_plane` (element images) and `_upsert_page` (title-block
template) both call `_resolve_path(path)` before touching disk. If the
embedded path exists, nothing changes. If not, `_load_path_remap()` reads
`~/.config/cloud2section/path_remap.json` — a **machine-local** file, never
part of the project/TOML/macro — a JSON list of `{"from": "<old prefix>",
"to": "<new prefix>"}` objects, tried **in order**; the first substitution
that exists on disk is used. No match falls back to the original path
unchanged. Rules are cached per macro run.

```json
[
  {"from": "/mnt/server/Projects", "to": "/home/user/Projects"}
]
```

Rules are plain prefix substitutions, so one rule can cover an entire root
that's structurally identical on both machines; a project needing a
longer/more-specific override should have that rule placed **before** the
general one, since the first substitution that resolves wins. A rename/move
rule can be left in the file permanently even after the macro is eventually
regenerated for that project — the freshly baked-in path then already
matches reality, so the rule's branch is simply never reached (inert, not
wrong). This lives outside the project (not in the TOML) because it's a
property of *where a machine's copies of projects live*, not of any one
project.

`_upsert_plane` still returns `None` (skipping that element's image, leaving
whatever already exists untouched) when a path is genuinely unresolvable even
after remap — a re-run against a source that's gone missing can't blank out
a previously-good `ImagePlane`.

This is a macro-only concern — the DXF exporter references images relative
to the DXF file (or by basename for the split), and the IFC exporter's
texture URL is likewise relative; neither embeds an absolute path.

### Archiving a saved `.FCStd` (images are embedded, not just referenced)

Once the macro has run and you `Save As` a real `.FCStd`, that document's
`Image::ImagePlane.ImageFile` is a FreeCAD **included/embedded file
property** — the referenced PNG's bytes are copied *into* the `.FCStd` zip
container on save, not merely linked by path. So moving or archiving that
`.FCStd` file on its own — without re-running the macro against it — is
safe: reopening it later still shows every image, even if the original
project folder no longer exists. The path-remap mechanism only matters if you
*re-run the macro* against that (possibly relocated) document later.

## Section-line markers on floor plans

A plan's "To print" group also gets, for **every section** in the project
(facades are deliberately excluded — a facade doesn't "cut through" a plan
the way a section does), a 1 m tick mark at each end of that element's
real-world P1→P2 pick — not the full line, which would clutter the plan.
When the element's name ends `"... A - A"` style (`_SECTION_LETTER_RE`: a
single letter, dash, same letter again, trailing whitespace ignored —
`"Schnitt A - A"` and `"B-B"` both match, `"A - B"` and a bare `"AA"` don't),
that letter is also tagged as a `Draft::Text` object just beyond each tick's
outer end, in line with it. `_section_letter(name)` is recomputed fresh from
the current name every macro run, so relabeling a section (see below)
immediately relabels its tag, and removing the trailing letter (not
reachable through the GUI any more, see below) drops the tag entirely.

**Sections are auto-named `"A - A"`, `"B - B"`, ... (GUI-only, v0.36.0).**
`MainWindow._relabel_sections_metadata_only()` keeps every section's `name`
in `_section_letter_name(index)` form (spreadsheet-style column letters —
`"Z - Z"`, then `"AA - AA"`, ... — so the sequence never runs out) matching
its position in the project's `sections` list, top to bottom, metadata-only
(no re-render — it now runs as a first step of `_renumber_metadata_only`,
so it fires from every call site that function already had: reorder,
delete, `include_layout` toggle, project load, and after a foreground/
background run finishes). Every changed section's `state["name"]` is
updated in one pass first, decoupled from any disk I/O, so a failed cached-
render rename can only ever fall back to enqueueing a background re-render
under that section's real final name — never a throwaway temp. The on-disk
PNG/sections.json reconciliation runs second: a direct old→final rename
that would collide with another changing section's file still sitting on
the target name (the common case — two sections swapping letters) is routed
through one throwaway *disk-only* temp name for just the blocked side,
revisited once its blocker has moved off that name; a section with nothing
cached yet has nothing to collide with, so it always goes straight to its
final name. A freshly drawn section is born with the next letter in
sequence instead of `new_section`. Reordering a section in the tree is
therefore how you change its letter — double-clicking a section in the tree
shows a status-bar hint instead of the rename dialog (facades and plans
keep free-form double-click renaming). This
is purely a GUI naming convention on top of the CLI-visible mechanism
above — a hand-edited TOML can still give a section any name; the GUI just
normalizes it back to the letter scheme the next time it touches that
project's element order.

**Geometry** (`_section_marker_lines`, host-side, precomputed to literal mm
values): for pick `P1 -> P2` with unit vector `u_hat`, the P1 tick runs from
`P1` toward `P2` by `_SECTION_TICK_LEN_MM` (1000 mm); the P2 tick runs from
`P2` back toward `P1` by the same length. The letter tag sits near each
tick's outer end, offset by `_SECTION_TAG_PERP_MM` (160 mm) toward the facing
side (`perp_hat = -n_hat`, same `-n` convention as the direction triangle),
plus `_SECTION_TAG_INWARD_MM` (170 mm) pulled back along the tick toward its
other end. `Draft::Text` grows its glyph **left-to-right and upward** from
the insertion point (the placement point is the text *baseline* — verified
on the exported page SVG, whose `<text>` has `y=0` at the group origin), so
two one-sided compensations keep the glyph on the offset side instead of
growing back over the line:
- `perp_hat.x < 0` → `_SECTION_TAG_HALFWIDTH_MM` (185 mm, ~half the letter's
  advance width at the printed size) is subtracted from X;
- `perp_hat.y < 0` → `_SECTION_TAG_DROP_MM` (250 mm, the letter's cap height
  at the printed size: 3.53 mm print em → 353 mm model em at 1:100, cap
  ≈0.7em) is subtracted from Y, so a downward-facing tag's glyph TOP ends up
  `_SECTION_TAG_PERP_MM` below the line — mirroring the clearance an
  upward-facing tag gets for free (v0.26.0 fix; real report: "A - A labels
  too high, should sit below the line" on a plan whose Schnitt A - A faces
  south; verified by measuring the offscreen-exported page SVG: glyph top
  1.6 mm below the line).

**These constants are an empirical fit, not a closed-form derivation** —
tuned against a real corrected `.FCStd` file the user hand-placed labels in,
then refined over several more rounds of visual feedback (each round moved
the same two knobs by the same step size the previous round introduced:
`_SECTION_TAG_INWARD_MM` 80→110→140→170, `_SECTION_TAG_HALFWIDTH_MM`
70→140→210, then →185 scaling with the v0.26.0 10 pt font, 8→7.06). Expect
this to need further nudging on new real-world examples; if so, keep
adjusting these knobs rather than introducing new correction terms. No
`Justification` override is applied (an earlier attempt was reverted — the
corrected reference file's accepted-correct labels had none set, so
`Draft::Text`'s default anchor must be left alone; the constants above are
fit directly against that default — the `_SECTION_TAG_DROP_MM` Y shift is a
placement offset in that same spirit, not an anchor change).

**`Draft.make_text()`'s placement-point argument name isn't stable across
FreeCAD versions** — never pass a placement into `Draft.make_text()` itself
(a `point=` kwarg raised `TypeError` on at least one real build). Create with
just `Draft.make_text([text])` and set `.Placement` immediately after,
identically on both the create and get-or-create paths.

**Z height**: these objects sit at `_Z_FLAT_MM + _Z_LINE_LIFT_MM`, one notch
above the plan's own opaque image plane, for the same reason the Z0 Level
line needs the lift — these markers are drawn directly on top of the plan
image and would otherwise render hidden underneath it.

**Objects**: `_upsert_line` for the two ticks per element (keyed by internal
Name, unique per plan+element pair since the same section crosses every
floor). The letter tag is `_upsert_text` (`Draft::Text` via
`Draft.make_text`), keyed by `_find_by_key_any` (same `C2SKey` idiom as Arch
containers, since `Draft.make_text` also can't take a controllable internal
Name). `Draft::Text` specifically is required (not `App::Annotation`/generic
`Part::Feature`) because `TechDraw::DrawViewDraft` has dedicated, scale-aware
support for rendering Draft Text/Dimension objects as real vector text on the
page.

Emitted only when `page_template` is set **and** that specific plan has
`include_layout=True`; the section side has no independent gate — a section
without its own print page still contributes tick marks (and its letter, if
any) to every plan, since the marks describe where its cut crosses the plan.

## DraftView print formatting: line width by scale, fixed font size

`_upsert_draft_view` also sets two `TechDraw::DrawViewDraft` properties
controlling how the live "To print" content renders on paper, independent of
its own FreeCAD 3D-view properties:

- **`LineWidth`** — `0.05` mm at `"1:100"`, `0.1` mm at `"1:50"`
  (`_DRAFT_LINE_WIDTH_BY_SCALE`, falling back to the `"1:100"` value for
  anything unrecognised).
- **`FontSize`** — a fixed `7.06` (`_DRAFT_FONT_SIZE`) regardless of scale.
  **DrawViewDraft prints Draft texts at an em size of `FontSize/2` mm on
  paper** (measured on FreeCAD 1.1.1 via offscreen `exportPageAsSvg`; the /2
  is Draft's own `get_svg` "fontsize/scale/2"), so 7.06 prints at 3.53 mm =
  **10 pt** text (user request). The view's FontSize governs **every** Draft
  text in the view uniformly; each text object's own `ViewObject.FontSize`
  is ignored on the page (only `FontName` and `Justification` are read —
  verified in `Draft/draftfunctions/svg.py`) — so the user's own hand-added
  texts automatically print at the same size, whatever size they were
  created at. The letter tags' own **3D-view** size follows the BIM
  annotation-scale convention (a Draft::Text displays at
  `FontSize × ViewObject.ScaleMultiplier` — Draft's `view_text.py`):
  `_upsert_text` sets `FontSize = _SECTION_TAG_FONT_MM` (3.5 mm = 0.35 cm =
  10 pt, the print-size em) and `ScaleMultiplier` = the `proj.scale`
  denominator (100 at 1:100 → 350 mm displayed). **`ScaleMultiplier` MUST be
  set explicitly** — `Draft.make_text` seeds it from the importing session's
  own `DefaultAnnoScaleMultiplier` preference (the Draft/BIM statusbar
  annotation-scale widget writes `1/scale` there), so an earlier version
  that baked the full 350 mm into `FontSize` and left the multiplier alone
  rendered tags 35 m tall in any session whose annotation scale was already
  1:100 (real report: "text labels are huge after macro import … 35 cm
  instead of 0.35 cm", from a Building Euro (cm) user).
- **`LineSpacing`** — `4.20` (`_DRAFT_LINE_SPACING`): the baseline-to-
  baseline distance of a multi-line Draft text in **mm on paper**,
  scale-independent (measured: `LineSpacing=3.0` → lines exactly 3.0 mm
  apart in the exported SVG; = 1.2 × the 3.53 mm em, normal single
  spacing). This view property is the ONLY spacing knob that reaches the
  page — both the Draft preferences' line-spacing factor and each text
  object's own `ViewObject.LineSpacing` are ignored by DrawViewDraft
  (verified: byte-identical export after changing either). FreeCAD's
  default of `1.0` (= 1 mm) made every multi-line text's lines overlap at
  any legible font size, which is why the macro must always set it.

Both are set in their **own** `try/except`, deliberately separate from the
`Source`/`Scale`/`X`/`page.addView()` try block above them, so a property
glitch here can never again skip that essential wiring (the exact failure
mode the `Source`-as-a-list bug warns about — see "Print pages" above).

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
2b. **Auto cell size** (`_auto_cell_size`, when `auto_cell=True` — the CLI sets
    it for every surface render): coarsen `cell_size` to the in-slab density so
    each pixel holds ~2 points, clamped to `[project cell_size, 0.10 m]`.
3. Compute pixel indices `(row, col)` (same grid as xray)
4. **Single-pass sort-based rasterize** (`_rasterize_depth_rgb`):
   `flat_idx = row*n_cols + col`, then `order = np.lexsort((-w_f, flat_idx))`
   groups points by pixel with the frontmost point first in each group, and a
   boolean adjacent-diff picks out each group's first entry in one vectorised
   pass — giving both `pix_depth` (max w) and `pix_rgb` (frontmost colour, or
   mid-grey if no RGB) in one pass instead of an older two-pass
   `np.maximum.at` + winner-mask re-scan.
5. **Dilation** (`_dilate_points`): give each filled pixel a `point_size`²
   (or disk, above `_CIRCLE_THRESHOLD`) footprint, **depth-aware** — see the
   "MUST stay depth-aware" warning under "render_mode and point_size" above.
   The cross-cloud merge in the per-cloud-override path is separately
   depth-aware too (whichever cloud is frontmost per pixel wins).
6. Compose white where still empty (no interior hole-fill — removed; a
   coverage gap now stays a visible pinhole), `np.flipud`, return 24-bit RGB.

**Why surface-mode facades render slower (resolved): fine cell_size used to
be much worse than the pixel-count ratio predicts, and hole-fill was removed
rather than optimized.** Measured on a real
222M-point facade: 57s at 5mm/px vs. 7m12s at 2mm/px — far worse than the
6.25× pixel-count ratio alone predicts, because CPU utilization collapsed
under memory pressure from the flood-fill/splat buffers (211M minor page
faults vs 22M at 5mm). Root cause was structural, not point-count: the old
rasterize made two chunked `np.maximum.at` passes where one sorted pass
suffices (fixed, see step 4), and the old interior-hole flood-fill was an
iterative border-BFS over the **whole pixel grid** (cost scaled with
`1/cell_size²`, not point count) with no equivalent step in xray at all —
this was removed entirely, no replacement; the accepted product tradeoff is
that a coverage gap now renders as a visible pinhole instead of being
auto-closed. The Cell size dropdown (GUI: Project settings > Settings tab,
moved from the Clouds panel in v0.34.0) remains the independent lever for
pixel-count-bound cost; surface mode's point-bound
costs (`_project_filter`, the sort) don't shrink with `cell_size`.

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
    collapsible) — three independently resizable, bordered QGroupBox blocks
    on the LEFT (with the tab bar at the canvas bottom, this keeps the
    sidebar's bottom edges from visually competing with the tab bar):
      QGroupBox "Clouds"     — QTreeWidget (ungrouped clouds + collapsible scan
                               groups; see "GUI surface" further down) +
                               [Add point cloud] + [Add scan group…]
      QGroupBox "Sections"   — context buttons ABOVE the tree:
                               [+Plan][-]  or  [+Facade][+Section][-], then
                               QTreeWidget (roots Plans, Facades, Sections)
      QGroupBox "Parameters" — QScrollArea(_AutoStackedWidget — props forms),
                               scrollbar only appears if the block is resized
                               smaller than the current form's content
    Right: QTabWidget (tabs at bottom, South position)
      Tab 0 "Plans":              SideViewCanvas (XZ elevation X-ray)  ← default, leftmost
      Tab 1 "Facades & Sections": TopViewCanvas (XY top-down X-ray)
  StatusBar
```

Sidebar stretch factors: `0` Clouds / `1` Sections / `1` Parameters
(`setSizes([160, 340, 340])`).

**Splitter handles are widened + hover-highlighted (v0.39.0, real user
report: the default hairline handle was genuinely hard to grab).** Both
`_h_split` (sidebar/canvas) and `_side_split` (the three sidebar blocks) get
`setHandleWidth(10)` plus a stylesheet (`QSplitter::handle:hover`/`:pressed`
→ `palette(highlight)`) so the grab target is both bigger and visibly
discoverable on hover — purely cosmetic, doesn't change any layout
behavior/stored sizes. **The stylesheet is set on each `QSplitter` directly
(`splitter.setStyleSheet(...)`), never on the `QMainWindow`** — Qt's
`QStyleSheetStyle` can make any stylesheet anywhere in the ancestor chain
push every descendant widget onto the CSS-driven paint path, which has real
quirks around a widget's own `setPalette()` calls (e.g. `_OptBlankMixin`'s
grey placeholder text on a blank override field); scoping it to the two
splitters, which have no other styled descendants that matter, avoids that
risk entirely rather than trusting it can't happen.

### Menus

- **File**: New project / Open project / Save / Save As / Close Project / Open Cloud
  (Ctrl+Shift+O) / Project settings… (Ctrl+I) / Quit. Close Project prompts to save
  unsaved changes, then resets to the empty default state and clears both
  canvas preview images.
- **Edit**: Undo (Ctrl+Z) / Redo (Ctrl+Shift+Z)
- **Process**: Process all (Ctrl+R) / Process selected (Ctrl+Shift+R) / Regenerate
  Preview (enabled when a cloud is linked). "Process …" runs the CLI to render
  section PNGs (`--no-macro`); "Regenerate Preview" only rebuilds the GUI
  top/side preview.
- **Export**: Export DXF… / Export IFC… / Export FreeCAD Macro (Ctrl+E) — see "Exports" above.
- **Window**: Show Log (Ctrl+L) / Project Information / About cloud2section.
  Project Information is a small, non-modal, read-only summary — file name,
  TOML path, output folder, project-default cell size/render mode,
  facade/section/plan counts, and the cloud list — refreshed every time it's
  opened, so it can be left open while editing.

**Window title (`_update_title`, v0.36.0)** is `"cloud2section"` for a
brand-new, not-yet-saved project, else `"cloud2section — <name>.toml"` (the
open TOML's filename only — user request, so the taskbar/window switcher can
tell projects apart). Still no full path or dirty marker; that information
lives in Window > Project Information instead.

### Undo/redo

Snapshot-based on `self._state` (deep copies). Every mutation funnels through
`_mark_dirty()`, which restarts a 500 ms settle timer; when it fires,
`_commit_undo_state()` pushes the previous state if changed — so a burst of
edits collapses into one undo step. `_undo`/`_redo` swap between undo/redo
stacks and call `_apply_state()` (rebuilds canvas + tree). History resets on
open/new. Stack capped at 50.

### Props panel formatting

`_PropsBase` gives every row a fixed-width left-aligned label and
`_std_field()` makes inputs expand uniformly. `_finalize_labels_shared`
(called once, after all three props widgets exist) takes the widest label
text across all of facade/section/plan props and applies that one width
everywhere, so switching pages never shifts where input fields start. Spin
boxes show 2 decimals except pixel size (`cell_size`, 3 dp). `QLocale` is
forced to `.` decimal separator regardless of system locale. Override spins
have an inline "✕" clear button that resets them to blank (= project default).

`_AutoStackedWidget` (`_props_stack`) sizes itself to `currentWidget()`
instead of Qt's default max-size-over-all-pages, so a shorter page doesn't
sit inside space sized for the tallest one.

The per-section override fields "Slab depth", "Depth layers" and "Pixel
size" were removed from the props forms — legacy `slab_depth` migrates into
`w_back` on load; `n_voxel_layers` always uses the project default (64); for
xray renders `cell_size` is the project default, for surface renders the CLI
auto-coarsens it (`_auto_cell_size`) so there's no per-section pixel-size
control to expose. The effective value is logged (`… @ N mm/px`) and stored
in `sections.json`.

Override fields differ by type:
- **Facades**: Render mode only (fixed default depth slab, no depth controls).
- **Sections**: Depth in front (`w_front`), Depth behind (`w_back`), Render
  mode, and **Point size cut** (`cut_point_size`) — pixel width of the bold
  black cut line; blank = default 1, **explicit `0` disables the cut-line
  overlay entirely** (`_OptSpinInt` treats `0` as a real value here, distinct
  from the blank sentinel). Threaded through `project.SectionDef.cut_point_size`
  → `cli._process_vertical` → `overlay_section_cut(point_size=…)`.

**All three types show an "Include layout" checkbox** (TOML
`include_layout`) — the per-element opt-in that gates a TechDraw print page,
unrelated to render mode/depth. **Newly drawn elements start checked**
(v0.26.0 — `_on_facade_drawn`/`_on_plan_drawn` set `include_layout: True`);
the `SectionDef`/`PlanDef` schema default stays `False`, so existing TOMLs
without the key keep their opted-out behaviour on load.

Neither type shows a uniform Point size field any more — every cloud renders
at `_DEFAULT_SURFACE_POINT_SIZE` (2 px) unless overridden per-cloud in the
"Render from" group (shown only while render mode is surface).

**Render mode combo has no blank row** — lists only `xray`/`surface`, always
showing the mode that will actually render; loading an item with no explicit
`render_mode` displays the project-level default, and saving makes it
explicit in the TOML.

Field labels carry no parenthetical unit; the unit is a live suffix inside
the field (`1.00 m`, `3 px`).

**Grey default-value placeholder.** While an override field is blank and
unfocused, it displays the effective default (e.g. `2.00 m`) in grey via a
swapped `QPalette` — display-only; clicking in blanks it for typing, leaving
it empty restores the grey default. Arrow keys/spin buttons on a blank field
seed from the shown default rather than the internal sentinel value.
`_OptSpinInt`'s blank sentinel is `minimum - 1` (not a hardcoded `0`), so
`minimum` itself is always a legitimate enterable value — this is what lets
`cut_point_size` use `minimum=0` so a literal `0` can be typed to disable the
overlay, distinct from leaving the field blank (→ default 1).

**Clouds panel**: a `QTreeWidget`, 3 columns (name · point count in
millions · "Clean" state) — one top-level leaf per ungrouped cloud, one
collapsible top-level item per scan group (its members as children, lazily
populated on first expand) — see "GUI surface" under "Scan groups +
point-cloud cleaning" above for the full right-click Re-link/Clean/Remove
menu, folding, group-rename, and clean/missing-file visibility behavior.
Below the tree: **Add point cloud** and **Add scan group…** buttons (adding
a cloud no longer auto-renders the preview — it's triggered explicitly).
Loading/preview/error status goes to the status bar, not an in-panel label.

**Cell size / transparent PNG / dark background PNG / create tiles for PNG
(Project settings > Settings tab, v0.34.0 — moved off the Clouds panel,
staged like every other field on that dialog; "Generate PNG for dark
background" added v0.35.0).** The "Cell size:" combo
(`CELL_SIZE_OPTIONS_MM = (2, 3, 4, 5)`) edits the project-wide `cell_size`
(metres) — a resolution/speed/weight trade-off: coarser means fewer pixels
per image (faster render, smaller PNGs, lighter FreeCAD decode footprint —
see the CAD tiling/decode-budget notes under "Exports"). It displays the
**closest** of the 4 presets to the stored value but (uniquely among this
dialog's fields) does **not** sync that displayed value back into
`_pending` — never silently rewriting a legacy/hand-edited non-preset value
merely by opening the dialog. On Save, if Cell size, "Generate transparent
PNG" or "Generate PNG for dark background" actually changed, **every**
element name is enqueued for background re-render (the same "enqueue
everything" treatment the old live Clouds-panel controls gave them, since a
resolution/ink/paper change invalidates every already-rendered PNG) —
"Create tiles for PNG" needs no re-render at all (export-time-only
setting). Re-running the macro afterward syncs an already-open FreeCAD
document for free — `_upsert_plane` updates `ImageFile`/`XSize`/`YSize` on
the existing `ImagePlane` rather than creating a new one.

**Re-linking a missing cloud.** A missing cloud's row shows in red. Right-
click it (or a group/multi-selection — see above) and choose **Re-link…** to
open a file picker and repoint its `path` without changing its name. Before
any cloud read (preview or generation), `_ensure_clouds_present()` prompts
to re-link every missing cloud in turn; aborts the operation if the user
declines or any remain missing.

**Portable cloud paths.** All cloud paths are stored **relative to the TOML
folder** (`_store_cloud_path`, `os.path.relpath`) so the project stays
portable across a different absolute sync root (NAS vs. Syncthing). Falls
back to an absolute path only when there's no TOML yet or no relative path
exists (different Windows drive).

**Save As** re-relativises every cloud path against the new TOML location.

**Drag-and-drop**: dropping a local `.toml` file anywhere on the window
opens it (with the usual unsaved-changes prompt first); dropping
`.las`/`.laz`/`.e57` files adds them as point clouds (`_add_cloud_paths`,
the same flow as the "Add point cloud" button — one preview regeneration for
the whole drop). A `.toml` in the same drop wins over any cloud files (it
replaces the state they would be added to). The whole window works because
`_CloudCanvas` opts out of drops (`setAcceptDrops(False)` on view +
viewport) — QGraphicsView otherwise accepts drops by default and its scene
swallows the drag events, which made the canvases dead zones for drops.

**Window geometry** is persisted via `QSettings`; falls back to 1400×860 on
first run.

### Canvas items

**`FacadeItem`** (in `TopViewCanvas`):
- `sec_type="facade"`: line only (thick) + direction triangle + P1/P2 handles
- `sec_type="section"`: rectangle with fill + all 4 handles (P1, P2, front, back)
- Body drag (click+drag on item body, NOT a handle) translates P1+P2 together
- Direction triangle (orange): click reverses P1/P2 → flips n_hat
- **Canvas normal `FacadeItem._uvn` = `u_hat × ẑ` = `(uy, -ux)` MUST stay the
  same outward/camera side (+w) the CLI renders** (matches
  `geometry.define_vertical_plane`) — the front/back rectangle and both depth
  handles are positioned from this `n` and must always match what the CLI
  actually renders. This has regressed once already (an earlier version used
  the CCW normal for everything including the rectangle, mirroring the whole
  display relative to the rendered slab) — do not flip `n` again.
- The drawn triangle **icon** itself points at `-n` (into the cut/viewing
  direction) — this is a pure display rotation local to the triangle-drawing
  block only; it has no effect on `_corners_scene()`, the handles, or
  `on_reverse`, so it can never desync from what actually renders. (An
  earlier version drew the triangle at `+n` with an "OUT" text tag; users
  found the arrow's meaning unintuitive for a freehand-drawn line, so this
  was replaced with the simpler "points into the cut" convention, no tag.)
- Default render_mode: "surface" for facades, "xray" for sections
- New sections default to `w_back=1.0` m so the back handle is immediately reachable

**Shift+snap** (draw mode): hold Shift while drawing a facade/section to
constrain the line to horizontal or vertical (snaps to whichever axis has the
larger delta).

**Shift+lock on resize**: hold Shift while dragging an existing endpoint
handle to keep the line's current angle (only length changes); without
Shift the line re-orients freely. (Different from drawing, which snaps to 90°.)

**Delete key**: deletes all selected sections with a confirmation dialog
(same as the "−" button).

**`PlanBandItem`** (in `SideViewCanvas`): horizontal band spanning full
canvas width, top/bottom handles.

### Middle-mouse pan / Shift+left pan

`_CloudCanvas` manually tracks pan state and adjusts scroll bars directly on
middle-press/move/release — does NOT use Qt's `ScrollHandDrag` (left-button only).

**Shift+left-click also pans (v0.39.0, real user report: no middle-click on
a trackpad).** Gated to when the click lands on empty canvas or the
background image itself (`self.itemAt(event.pos()) in (None, self._bg_item)`)
and `not self._draw_mode` — an interactive item under the cursor (a line, a
resize handle) keeps Shift for its OWN meaning (drawing's axis-snap, or a
handle's angle-locked resize — see "Shift+snap"/"Shift+lock on resize"
above), so this must never intercept a click that lands on one. Shares the
same `_pan_last` state as the middle-button path; release is triggered by
either `MiddleButton`, or `LeftButton` while `_pan_last is not None`.

### Progress dialog

`ProgressDialog` is a shared dialog for CLI generation and cleaning — status
label, progress bar (indeterminate for generation, determinate for
cleaning), Cancel (confirms before emitting `cancel_requested`, dynamically
connected depending on context). **Cloud preview loading does NOT use it**
(v0.39.0 — see "Preview loading is non-modal" below): a popup window, even
non-modal, still visually sat in front of everything and could steal focus
each time progress updated, which got in the way of the exact things a
non-modal load was supposed to allow (real user report: couldn't
comfortably edit Project settings or toggle Clean on a scan group while a
large group was loading). Preview-load progress lives entirely in the
status bar instead — see below.

### Freeze during generate

`_set_generating(True/False)` disables tabs, props form, tree, and add buttons.

### Generate mechanism

`_run_generate()` spawns the CLI as `sys.executable -m cloud2section run
<toml>` via `QProcess` (a `cloud2section/__main__.py` makes `-m` work). **Do
not** guess the console-script path from `sys.executable.parent` — wrong
under Flatpak. `errorOccurred` is connected so a `FailedToStart` launch
failure can't silently hang the modal progress dialog forever.

### Preview cache (top/side X-ray)

Cached in the project's sections folder (`preview_top.png`,
`preview_side.png`, `preview_meta.json` with the ordered cloud-path list and
bounds) so reopening a project never re-reads the multi-GB clouds. Keyed to
the ordered cloud-path list, compared as files resolved against the TOML
folder (not raw strings) — so the same project opened from a different sync
root, or with an absolute→relative path migration, still hits the cache; a
resolved-set/order mismatch invalidates it and prompts the user to
Regenerate.

Flows: adding the first cloud renders+caches the merged preview; Open
Project loads the cached preview with no cloud read (shows "no preview —
click Regenerate" if missing, warns if the cloud itself is missing); the
Regenerate preview button re-reads and re-caches on demand.

**Preview loading is non-modal** — unlike Process (which still fully blocks
via `_set_generating(True)`), a preview load never calls `_set_generating`,
so drawing/editing/the tree — including Project settings…, so title-block/
owner/site info can be filled in while a large scan group is still loading
— stay usable during the multi-GB cloud read. Guards against a second
overlapping load.

**Preview-load progress shows ONLY in the status bar, not a popup dialog
(v0.39.0, real user report).** `MainWindow._load_progress_bar` (a thin
`QProgressBar`, `setFixedSize(140, 16)`) and `_load_cancel_btn` are
permanent status-bar widgets (`self._status.addPermanentWidget(...)`,
right end of the bar — Qt's own convention), created once, hidden until
`_start_cloud_load` shows them and hidden again by every completion path
(`_cancel_load`, `_on_load_ready`, `_on_load_error`). `_on_load_progress`
sets the bar's value and folds the percentage into the status message
text (`f"{msg} {pct}%"`) rather than a separate label. `_load_cancel_btn`
reuses the same confirm-then-cancel UX `ProgressDialog._on_cancel` used to
provide (`_on_load_cancel_clicked` → `QMessageBox.question` → `_cancel_load`
on Yes) — cancelling a load is still possible, just from the status bar
instead of a dialog button. `ProgressDialog` itself (`self._progress_dlg`)
is never shown or touched anywhere in the cloud-loading flow any more —
still used for Process/Clean, which are deliberately unaffected (Process
already fully blocks via `_set_generating`; Clean already gained its own
"interrupt an in-flight load" flow — see below — and stays modal since a
cleaning batch is a deliberate, focused action, not something you'd want
to keep editing project settings alongside).

**`CloudLoader` streams per-file, never resident-loads the whole project
(v0.39.0 fix for a real crash: 100 .e57 stations loaded, 350 OOM-killed).**
The old implementation read every cloud fully into one concatenated float64
array before rendering either preview — for a ~300-station scan group that
is the same tens-of-GB aggregate ceiling CLAUDE.md already documents as
unsolved for the final per-section render (see "Not solved by this
feature" under "Scan groups + point-cloud cleaning" above), except it hit
on the very first preview, before the user could do anything at all.
`CloudLoader.run()` calls `projection.render_top_and_side_streaming` — the
GUI's actual call site — which reads each file only ONCE per pass (2
reads/file total for both views together), not the 4 reads/file that
calling the single-view `render_top_view_streaming`/`render_side_view_streaming`
independently would cost (both views share the same x axis and the same
two passes' worth of file I/O). Those two single-view functions still exist
(built on the shared `_generate_xray_streaming` core) — kept as the parity
oracle `tests/test_projection.py` checks the combined function against, and
as standalone utilities for a hypothetical single-view-only caller — but
CloudLoader itself only ever calls the combined one. Both share the same
two-pass shape: a bounds pass (exact running min/max of the depth axis(es)
+ a capped, evenly-strided reservoir sample of the in-plane axes feeding
the existing `_compute_grid_bounds`) and an accumulation pass (the same
chunked voxel-id-encode-and-`np.unique`-dedup `generate_xray` already does
per array-chunk, just chunked by FILE, with per-file unique-id arrays
merged periodically) — never holding more than one file's points resident.
Dedup happens on voxel ids (bounded by grid size, not point count), so the
result is exact, not a per-file approximation that could double-count a
voxel two overlapping stations both hit — verified bit-identical against
the whole-array `render_top_view`/`render_side_view` (and the combined
function verified bit-identical against the two independent streaming
calls) in `tests/test_projection.py` whenever no file's points needed
subsampling.

**Known trade-off, stated plainly rather than engineered around: every
file is now read TWICE regardless of project size** (once per pass), where
the old whole-cloud-resident loader read it once. For a typical small
project (1-2 photogrammetry/lidar clouds) — the common case — this makes
the very first preview load measurably slower to fix a problem
(OOM/wall-clock at ~300 files) that small project doesn't have. Grid-bounds
outlier trimming is also now reservoir-sampled rather than exact. Both
accepted since this is only ever the interactive on-screen preview, never a
final exported render (those still go through the existing single-pass
`generate_xray`/`_load_all_clouds` path, whose own aggregate-memory ceiling
for a 300-station full render remains the stated open problem). A cheap
future lever if the small-project slowdown matters: `_cloud_point_count`
already sums file headers for free, so a total-points threshold could route
a small project back to the old resident `render_top_view`/`render_side_view`
— not implemented, since that's a product trade-off for the user to make,
not to silently decide.

**Cleaning can interrupt an in-flight preview load, not just wait for it
(v0.39.0)** — `_clean_clouds()` used to hard-block ("Wait for the cloud to
finish loading") whenever a preview was still loading, which was
particularly painful right after "Add scan group…" on a large station
count, since that's exactly when the user most wants to flip Clean on and
start cleaning immediately. The preview loader touches no project state —
only reads files and renders images — so terminating it mid-read is safe
(the same `QThread.terminate()`+`wait()` the progress dialog's own Cancel
button already uses, reused via the existing `_cancel_load()`). `
_clean_clouds()` now offers a confirm ("Cancel it now and start cleaning?")
instead of blocking; declining leaves the load running untouched.
**`self._clean_interrupted_load` is set the moment a load is actually
interrupted and consumed by `_restore_interrupted_preview()` on EVERY exit
path** — not just a successful clean (`_on_clean_proc_done` already
unconditionally refreshes the preview there, since cleaned output changed
anyway) but also Cancel, a launch error, or bailing out before the clean
subprocess even started (nothing was actually enabled to clean / another
process already running) — a real gap found during review: the first
version only restored the preview on success, so interrupting a load and
then cancelling (or hitting "nothing to clean") left no preview at all and
nothing retrying.

### Draw-preview lifetime (crash fix)

The interactive draw preview reuses a single persistent `QGraphicsItem`
updated via `setLine()`/`setRect()` per mouse-move, instead of remove+add
churn — the old churn freed items still referenced by a pending
`paintEvent`, causing a use-after-free segfault on a large/slow scene.
`mouseReleaseEvent` tears the preview down *before* emitting the
`*_draw_requested` signal, so no removed item lingers during the reentrant
scene update.

## Packaging

Distribution is via **Flatpak** — `packaging/flatpak/`. App ID
`com.scanarc.Cloud2Section`. `build-flatpak.sh` builds against the
`org.freedesktop.Platform//24.08` runtime (Python 3.12) and emits a single
`cloud2section-<version>.flatpak` bundle installable on any distro. Deps are
pip-installed from PyPI manylinux wheels at build time (no runtime network).
Sandbox uses `--filesystem=host` because the generated `.FCMacro` embeds
absolute image paths and the app reads/writes clouds anywhere. (The
`--talk-name=org.freedesktop.Flatpak` permission added in v0.28.0 was removed
in v0.29.0 together with the macro-install menu item it served — see
"Bundled ScanArc FreeCAD utility macros" above.) GUI is the
`command` (`cloud2section-ui`); CLI via `flatpak run --command=cloud2section
…`. The desktop/icon/metainfo basenames must equal the app ID.
`build-flatpak.sh` reads the version from `__init__.py`.

**Rebuilding keeps the app content current — the AppStream metadata used to
not (v0.28.0 fix).** `flatpak list`/GNOME Software display the version from
the exported AppStream `<releases>` list in
`com.scanarc.Cloud2Section.metainfo.xml`, NOT from the actual installed
binary — that list was hand-authored and had gone untouched since v0.13.0
while ~15 versions of real feature work shipped after it, so a routine
`build-flatpak.sh` rebuild always installed current app content (confirmed:
the app's own About dialog, which reads `__version__` directly, was always
correct) while `flatpak list` kept reporting v0.13.0 regardless. `build-
flatpak.sh` now runs `packaging/flatpak/sync_metainfo.py` first, which
inserts a `<release version="…" date="…">` entry for the CURRENT
`__version__` as the first child of `<releases>` (AppStream's expected
descending-by-version order) — idempotent, so re-running a build without a
version bump is a no-op. The entry's description is best-effort, derived
from this repo's own commit convention (a version-bump commit subject is
`"feat: v<version> — <summary>"`, found via `git log --grep`); if no such
commit exists yet (version bumped in-tree but not committed), the entry is
inserted bare (`<release version="…" date="…" />`, no `<description>` —
AppStream doesn't require one) rather than guessing at content, and stays
bare even after a later commit adds the matching message (the idempotency
check only looks at whether *a* release entry for that version already
exists, not whether it has a description) — in practice this only bites the
rare version bumped mid-session and rebuilt before committing.

For local dev use an editable venv install (`pip install -e ".[gui]"`).

## Versioning

`__version__` is set in `cloud2section/__init__.py`.
Current: **0.40.0** (pyproject.toml carries the same version — keep in sync)

## License

AGPL-3.0-or-later (`LICENSE` at repo root; declared in `pyproject.toml`'s
`[project] license` field). Chosen over plain GPL-3.0 specifically to close
the SaaS loophole: GPL's copyleft only triggers on *distributing* the
software, so a network service built on GPL code never has to release its
modifications since nothing is ever distributed to end users. AGPL adds a
clause requiring source to be offered to users interacting with a modified
version over a network.

## Image margin

Images get a proportional margin of **10%** of each axis extent on every side
(`_MARGIN_FRAC` in `projection.py`, applied in `_compute_grid_bounds`). The
project-level `padding` (metres) is an *extra* absolute margin on top of that
(default `0.0`). Shared helpers `_compute_grid_bounds()` / `_project_to_pixels()`
are used by both `generate_xray()` and `generate_surface()`.

## Outlier clipping: percentile ∪ gap-connected extent

Image bounds must exclude isolated outliers (birds, stray returns) without
cropping real geometry. A pure percentile clip cannot tell the two apart by
count alone and **cropped a real chimney** (v0.26.0 fix): the chimney above a
roof held ~10k of 135M points — far under the 0.1% percentile — so
`_compute_grid_bounds`' old clip set v_max below its top (out-of-bounds
points are then *clamped into the edge pixel row* by `_project_to_pixels`,
smearing/cutting them), and `render_side_view`'s old 99.99% z-quantile
`v_clip` dropped it from the GUI side preview entirely.

Fix: `projection._connected_range(x)` histograms one axis
(`_TRIM_BIN_M = 0.25 m` bins; a bin is occupied at ≥ `max(4, N·1e-6)` points)
and walks outward from the densest bin, stopping only at a run of more than
`_TRIM_MAX_GAP_BINS = 2` empty bins — so anything *gap-connected* to the main
mass survives (a sparse chimney has no air gap below it), while isolated
clusters beyond an air gap don't. Both consumers take the **union** of the
old percentile/quantile bounds and the connected extent per axis
(`_compute_grid_bounds` for every render; `render_side_view` for the preview
z-clip): only points beyond an air gap AND outside the percentile are ever
clipped, so this can never crop more than the old percentile-only clip did —
a dense *detached* structure (neighbouring wall inside the slab) that the
percentile kept is still kept, even though the gap walk alone would drop it.
Note the cached GUI preview (`preview_side.png`) and existing PNGs only pick
the fix up after Regenerate preview / a re-render.

## Generation concurrency & memory

`cloud2section run` defaults to **sequential** (`--jobs 1`) — one image at a
time. The cloud is loaded once and shared, but each section's projection
allocates several GB of transient per-section arrays; running N sections at
once multiplies that working set, which OOM-killed large clouds. Sequential
bounds memory to one section's working set.

**GUI "Process all" uses `--jobs 0` (auto); "Process selected" and the
background queue stay sequential.** Process all is the slow whole-project
run where parallelism pays off most; Process selected is usually 1-2 items,
where it buys little; the background queue is not time-constrained the way
an interactive click is.

`--jobs 0` = auto, `--jobs N` = N workers (opt in for small clouds / high-RAM
machines). The parallel path uses a `ProcessPoolExecutor` with the **fork**
start method so workers inherit the cloud copy-on-write via module globals —
no pickling of multi-GB arrays.

**`--jobs 0` sizes itself from both CPU cores and available RAM.**
`_default_auto_jobs()` reads `MemAvailable` from `/proc/meminfo`
(`_available_ram_gb()`), reserves `_RAM_GB_RESERVED = 4` GB, and budgets a
per-worker GB figure — floored at 1, capped at `_AUTO_JOBS_CEILING = 8`.
Falls back to flat `min(cpu_count, 4)` when `/proc/meminfo` can't be read
(non-Linux or malformed).

**Two lessons from a real OOM crash, both load-bearing — do not undo either:**
1. **Must read `MemAvailable`, not `MemTotal`.** Sizing off total installed
   RAM (a fixed machine property) ignores memory already in active use by
   everything else running on a real desktop (browser, IDE, terminal).
2. **Must budget surface-mode jobs at a higher per-worker RAM figure than
   xray.** `render_mode="surface"` jobs are far more memory-hungry —
   especially the sort-based rasterize, which retains the whole in-slab
   point set for a single `np.lexsort` (a real 222M-point facade at 2mm/px
   measured ~21.5 GB peak RSS run sequentially). `_default_auto_jobs(has_surface:
   bool)` — known in advance from the built job list — budgets every worker
   at `_RAM_GB_PER_JOB_SURFACE = 10` GB when any job in the batch is surface
   mode, vs. `_RAM_GB_PER_JOB_XRAY = 3` GB otherwise (conservative: the
   scheduler can't know in advance which worker draws the expensive job).
   A flat 4 GB/worker budget crashed a real 20-core/64 GB desktop with 15
   concurrent workers alive (confirmed via `journalctl -k oom-kill`); the
   fixed formula gives 6 workers for the same machine/batch.

This is still a rough heuristic, not a guarantee: a project with unusually
fine `cell_size`, very dense/large clouds, or several huge surface-mode
facades landing on workers simultaneously can still exceed budget and should
pass an explicit, lower `--jobs N`.

`geometry.project_to_plane` computes `points @ axis - (origin @ axis)`
directly instead of materialising a `points - origin` copy, saving several GB
of transient memory per section.

### RAM-bounded chunked projection

Every render in `projection.py` projects + slab-filters the cloud in
**chunks** instead of whole-cloud arrays:

- `_chunk_pts()` sizes the chunk from `MemAvailable` (~10% of available RAM,
  clamped to 2M–64M points; 16M fallback off-Linux).
- `_project_filter()` returns only the in-slab points as **float32** (u, v, w
  [+ colors]) — plane-relative distances are metres-scale, so float32 error
  is < 0.01 mm, irrelevant at ≥ 1 mm pixels. Used by `generate_xray`,
  `generate_surface`, and `overlay_section_cut`.
- `generate_xray` builds voxel ids and runs `np.unique` **per chunk**,
  merging the per-chunk unique sets at the end — no full-cloud int64 array
  ever exists.
- `generate_surface`'s rasterize step deliberately does **not** loop in
  chunk-sized pieces (a single global `np.lexsort` over the already
  RAM-bounded retained set) — sorting per-chunk-then-merging would need its
  own merge logic for little benefit.

Net effect (measured on a 225M-point cloud): per-section transients went
from ~80–100 B/point (whole-cloud float64 + int64 voxel ids, which OOM-killed
32 GB machines) to ~12 B/point retained float32 plus one chunk of
transients. `tests/test_projection.py` asserts the chunked pipeline is
bit-identical to a single-pass run.

**The sort-based rasterize costs more memory than the old two-pass approach —
a measured, accepted tradeoff, not a bug.** On a real 222M-point facade at
2mm/px: 21.5 GB peak RSS vs. 17.2 GB before, but wall clock went from 7m11s
to 91s (4.7× faster, from ~9× fewer minor page faults) — the old
slowdown at fine cell_size was dominated by the (now-removed) interior
hole-fill's allocation churn, not by raw point count. 21.5 GB still leaves
headroom under the documented 32 GB minimum spec.

## Reordering elements

The Sections tree supports drag-drop reordering **within a category**
(cross-category drops rejected). A drop moves the state list, rebuilds
canvas items + tree, and marks dirty; re-running `run` emits `sections.json`
/ the macro in the new order. **Caveat:** the macro is idempotent by object
name, so re-running it does NOT reorder objects already in an open FreeCAD
document — the new order only appears in a fresh document.

## Multi-select and right-panel polish

**`_SectionTree` selection mode is `ExtendedSelection`**: Ctrl/Shift-click
selects multiple facades/sections/plans across categories (drag-drop
reordering still refuses to move an item between categories).

**Parameters are only ever editable for exactly one selected item** —
enforced structurally: with zero or 2+ items selected, the props panel
switches to a placeholder page rather than disabling fields.
`_on_tree_selection_changed` reads the full selection via
`itemSelectionChanged` (not `currentItemChanged`, which fires with the wrong
target while ctrl-click-extending a selection).

`_delete_selected_items` deletes every tree-selected item across however
many categories, applying deletions within one category in descending index
order (captured once, before any pops) so removing a higher index never
invalidates a lower pending one.

There is no in-panel "Generate" button — the background render queue + the
on-load staleness check make images converge automatically; manual
generation lives in the Process menu (Ctrl+R / Ctrl+Shift+R).

**`_OptSpinInt` step behavior around the floor/blank boundary**: pressing
the down arrow from a blank field seeds the real value from the shown
default and steps down from there (rather than being a no-op at
`minimum()`); stepping down from the floor value clamps back to the floor
rather than falling through to the blank sentinel. Net effect:
`3 → 2 → 1 → 0 → 0 → …`, and blank `→ 0` directly on the first down press.

## File dialogs

`main()` sets `QT_QPA_PLATFORMTHEME=xdgdesktopportal` before `QApplication`
so file dialogs use the modern GNOME (GTK4) chooser. Save dialogs
auto-append `.toml`. The last-used folder is remembered across sessions via
`QSettings`.

## Known issues / future work

- **FreeCAD cursor offset (resolved by design)**: all images are flat on the
  XY plane; the top working plane is always active. No per-section proxy,
  no cursor offset issue.
- `--only` flag re-loads the full cloud; a bounding-box pre-filter would
  speed this up for large clouds with many spatially separated sections (it
  does merge into the existing `sections.json` so untouched images keep
  their placement — only the cloud read is unoptimised).
- Intensity channel not yet used as alternative X-ray accumulation source
- `flip_y` option not yet implemented (may be needed for some FreeCAD versions)
- North orientation: implemented in v0.23.0 — see "Georeference: LV95
  origin, elevation, north orientation". Z0 Level line altitude labelling:
  implemented in v0.31.0 — see "Origin/altitude annotations". Still open:
  per-element absolute-height annotation on individual sections/facades
  (only the shared Z0 Level line and each plan's origin text carry it today).
