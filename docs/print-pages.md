# Print pages (TechDraw), georeference, drawing numbering

Every element (plan, facade, section) can get its own **TechDraw page**
bound to a bundled SVG title-block template (A3 or A1 landscape, see
"Paper size" below) with editable text fields filled in. Opt-in and fully
backward compatible: a project without `page_template` gets byte-identical
per-element macro output.

## TOML fields

All optional, under `[project]`: `page_template` (any truthy value turns
page generation on — see "Built-in template only" below), `paper_size`
(`project.PAPER_SIZE_OPTIONS`, default `"A3"`), `project_code`,
`project_title`, `building_name` (BIM Building object only — the page's
Building field is the per-element `building`, see the table below; TOML-only
since v0.67.1, no GUI field — a hand-edited value still round-trips),
`project_street`, `project_town`,
`owner_name`, `owner_address1/2`, `owner_label` (`project.OWNER_LABEL_OPTIONS`,
default `"Bauherr"` — the caption printed above the owner name/address, since
the party who ordered the plans isn't always the plot/building owner),
`plan_type`, `drawn_by`, `drawn_date`, `scale` (`project.SCALE_OPTIONS`,
default `"1:100"`).

**Per-element `include_layout`** (bool, default `False`) is the separate
opt-in gating whether *this* element gets a page — `page_template` alone
isn't sufficient. Upgrading a project with `page_template` already set
generates zero pages until each element's checkbox is ticked.

## Built-in template only (no custom path)

`cloud2section/resources/ScanArc_Template_A3.svg` /
`ScanArc_Template_A1.svg`, packaged via
`[tool.setuptools.package-data]`, selected by `proj.paper_size` via
`project.bundled_template_path(paper_size)`. A project-local custom
template path is no longer supported — `page_template` is purely an
on/off switch (any truthy value, including a legacy custom path from an
older TOML, means "on"); `load_project` always resolves it to the bundled
SVG for `paper_size`, ignoring whatever the stored value actually was.
`project.BUILTIN_TEMPLATE_SENTINEL = "<built-in>"` is the value the GUI
writes. **New GUI projects default `page_template` to the sentinel** — an
element only needs "Include layout" checked; nothing further to
configure. CLI `init` is unaffected (omits `page_template` entirely,
unnumbered filenames) unless added by hand. The bundled path re-resolves
fresh from the installed cloud2section version, so it needs no
per-machine path remap entry.

### Paper size

GUI: **Project settings → Drawing → Paper size**, directly below Scale —
a `QComboBox` over `project.PAPER_SIZE_OPTIONS`, staged into `_pending`
like Scale (see `ProjectSettingsDialog._on_paper_size_changed`). Changing
it and re-running `cloud2section export macro` (or Process all) swaps
which bundled SVG every page's `TechDraw::DrawSVGTemplate.Template`
points at — TechDraw derives the page's own physical dimensions from that
SVG, so no FreeCAD-side page-size property needs setting separately. Two
things our OWN macro-generation code (not the SVG) hardcode per paper
size, both in `freecad_macro.py`:

- The `PlanNr` text's "Grösse ISO {paper_size}" segment (dynamic, was a
  hardcoded `"A3"` literal before this field existed).
- The fresh "To print" `DrawViewDraft`'s `X`/`Y` centring — see
  `_DRAFT_VIEW_XY_BY_PAPER_SIZE`'s comment for the full reasoning. A1's
  title-block layout is NOT simply A3's scaled up (A3's title-block groups
  carry no SVG transform; A1's use a `rotate(90)`/`rotate(-90)` pair that
  composes to a translation, not scaling) — its placement was worked out
  by manually composing those transforms for the A1 template's raw
  coordinates, putting all title-block content within roughly
  x ∈ [655, 811] mm of the 841mm page. **Not yet visually verified against
  a real A1 TechDraw render.**

⚠️ **The bundled `ScanArc_Template_A1.svg`'s static (non-`freecad:editable`)
"Grösse ISO A3" title-block text mislabels every A1 print as A3.** It's a
leftover from being derived from the A3 template, and lives in the SVG
artwork itself — outside anything this codebase's macro generation can
override (only `freecad:editable`-tagged texts are set programmatically).
Fix it in the SVG directly (Inkscape), or tag it
`freecad:editable="PaperSize"` and add it to `render_macro`'s
`editable_texts` dict so the macro can set it going forward.

`project_title`/`building_name` are deliberately independent of
`proj.name` (the file-facing identifier — TOML base name, macro filename,
Arch Building label). Since v0.64.0 the project-level `building_name` only
feeds the Arch Building object's native `BuildingName` property; the
title block's Building field comes from each element's own `building`
(read from the TOML at macro time, so `export macro` picks up an edit
without a re-render).

## GUI: ProjectSettingsDialog

**File → Project settings…** (Ctrl+I). `QLineEdit` fields stage on
`editingFinished`; combos on `currentTextChanged`; date on `dateChanged`.
Edits are staged into `self._pending` (reset by `refresh()`); Save merges
into main state, Cancel (or any other close) discards. Tabs: **Project**,
**Owner**, **Site** (georeference, below), **Drawing** (drawn
by/date/type/scale/paper size), **Settings** (Cell size, transparent/dark
background PNG, Create tiles for PNG — see @xray-algorithm.md and
@exports.md; `_on_save` enqueues background re-render only when
cell_size/transparent/dark/origin_e/origin_n/origin_elevation/north_deg
actually changed — an origin/rotation change also re-renders the top/side
preview and, if any facade/section/plan already exists, warns that those
picks are now stale (see "Georeference" below) — `tile_big_png` never does).

**Smart paste on Site tab**: E/N/elevation `QLineEdit`s have no Qt
validator — `_on_origin_changed` parses via `_parse_lv95_coords`/
`_parse_meters`. Pasting an `"E N"` pair or `"E N altitude"` triple into
ANY of the three fields fills every field the paste carries (apostrophe
thousands-separators stripped; numbers assigned by LV95 magnitude, E ≈
2.4–2.9M vs N ≈ 1.0–1.4M). Elevation accepts a trailing unit (`"593.4m"`).

## SVG template fields (`freecad:editable`)

Thirteen `<text>` elements carry `freecad:editable="FieldName"` (matched
against `TechDraw::DrawSVGTemplate.EditableTexts`):

| Template text | editable name | Source |
|---|---|---|
| Project name | `ProjectName` | `proj.project_title` |
| Project Street/Town | `ProjectStreet`/`ProjectTown` | `proj.project_street/_town` |
| "Bauherr" caption | `OwnerLabel` | `proj.owner_label` (one of `project.OWNER_LABEL_OPTIONS`) |
| Bauherr name/address×2 | `OwnerName`/`OwnerAddress1/2` | owner fields |
| Building name | `BuildingName` | the element's own `building` (TOML per facade/section/plan, GUI "Building:" field); blank when unset — deliberately NO fallback to `proj.building_name` |
| Plan name (big) | `PlanName` | the element's own bare name as typed (never the number, never the "<building> " identity prefix a shared name gets) |
| Gebäudeaufnahme caption | `PlanType` | `proj.plan_type` |
| Gezeichnet von… | `DrawnInfo` | `f"Gezeichnet von {drawn_by} {drawn_date}"` |
| Masstab | `Scale` | `proj.scale` |
| Plan Nr. | `PlanNr` | `f"{project_code} {number} {name} {paper_size} {scale}"` |

`freecad:autofill` deliberately not used — texts are set directly and
deterministically since the macro runs unattended.

**Scale is user-selectable**, not estimated (an earlier `_suggest_scale`
size-estimate was removed — real print scale is only known once the
DraftView exists). `_scale_denominator(proj.scale)` parses `"1:N"` and
drives both the `Scale` EditableText and the DraftView's numeric `Scale`.

## Per-page SVG template variants (north sign + scale bars)

`TechDraw::DrawSVGTemplate` can only substitute `EditableTexts`, not
show/hide/rotate groups — so `template_svg.derive_page_templates()`
derives two project-specific sidecar SVGs (`<stem>_plan.svg` /
`<stem>_elev.svg`) into the sections folder; each page references the
variant matching its kind. Source template is never modified.

- **North sign** (`id="NorthSign"`): kept only on the plan variant,
  rotated by `north_deg` about the needle-wires bbox centre (SVG
  `rotate()` is clockwise on a y-down canvas = clockwise on paper, so
  `north_deg` is used directly). `_elev` variant removes the group.
- **Scale bar** (`Block_Scale_bar_50`/`_100`): on both variants, only the
  bar matching `proj.scale` survives.
- A missing/unparseable template passes the original path through
  unchanged + a warning; a template missing one of the three ids degrades
  gracefully (that manipulation skipped, warning).

## Pages live in a shared "Layout" group

Every element's `<name> Page` (+ Template + DraftView) files into one
shared `Layout` group directly under `Building` — **not** inside any
Level; only `<name> To print` (user's own traced content) stays inside
the Level. `Layout`'s `_nest` call is deferred to the very end of
`render_macro` so it always lands at the bottom of `Building`'s children.
Emitted only when `page_template` is set.

## Per-element macro objects (page_template + include_layout)

`<name> To print` group (label `"<number> to print"`, e.g. `"203 to
print"`) — starts **empty**; the user drafts by hand into it. `<name>
Page` (`TechDraw::DrawPage`) + `<name> Page Template`
(`TechDraw::DrawSVGTemplate`) get-or-create, `EditableTexts` refreshed
every run. **Page's `Label` = the composite `PlanNr` string** (with `":"`
→ `"-"`, invalid in exported PDF filenames — only the scale segment
contains one), so File → Export PDF suggests a sane name.

`<name> DraftView` (`TechDraw::DrawViewDraft`): `Source=<name> To print`
as a **single `App::PropertyLink`, NOT a list** (a list raises `TypeError`
that a surrounding try/except can silently swallow — a real regression
once left the view fully disconnected). `Scale=1/_scale_denominator(...)`.

**`DrawViewDraft.X`/`.Y` are absolute page coordinates (origin =
bottom-left; A3 landscape is 420×297mm centre (210,148.5), A1 is
841×594mm centre (420.5,297)), and MUST be set AFTER `page.addView(view)`**
— `addView` re-centres a freshly-added view as TechDraw's default
auto-placement, overwriting any earlier assignment. Values per paper size
come from `_DRAFT_VIEW_XY_BY_PAPER_SIZE`: A3 keeps the original
`X=180.0` (3cm left of centre, clears the title block), `Y=150.0`; A1 is
`X=390.5`, `Y=297.0` (see "Paper size" above for the reasoning and its
unverified-in-FreeCAD caveat).

## DraftView print formatting

`_upsert_draft_view` sets, in its **own** try/except (separate from the
Source/Scale/addView block, so a property glitch here can't skip that
essential wiring):

- **`LineWidth`**: `0.05` mm at `"1:100"`, `0.1` mm at `"1:50"`
  (`_DRAFT_LINE_WIDTH_BY_SCALE`, falls back to 1:100 value).
- **`FontSize`**: fixed `5.0` (`_DRAFT_FONT_SIZE`). DrawViewDraft prints
  Draft texts at `FontSize/2` mm on paper → 2.5mm. Governs
  **every** Draft text in the view uniformly (each text's own
  `ViewObject.FontSize` is ignored on the page — only `FontName`/
  `Justification` are read).
- **`LineSpacing`**: `3.0` (`_DRAFT_LINE_SPACING`), baseline-to-baseline
  mm on paper, scale-independent — the ONLY spacing knob that reaches the
  page (Draft prefs' line-spacing factor and each text's own
  `ViewObject.LineSpacing` are both ignored by DrawViewDraft).

## Section-line markers on floor plans

A plan's "To print" group also gets, for **every section** in the project
(facades excluded — a facade doesn't cut through a plan), a 1m tick mark
at each end of that element's P1→P2 pick. When the element's name matches
`"... A - A"` style (`_SECTION_LETTER_RE`), that letter is tagged via a
`Draft::Text` just beyond each tick's outer end.

**Sections are auto-named `"A - A"`, `"B - B"`, ... (GUI-only)** —
`MainWindow._relabel_sections_metadata_only()` keeps every section's
`name` in spreadsheet-column-letter form matching its position in the
project's `sections` list, metadata-only (no re-render), running as a
first step of `_renumber_metadata_only` (reorder, delete, include_layout
toggle, project load, run-completion call sites). A freshly drawn section
is born with the next letter in sequence. Reordering a section in the tree
is how you change its letter — double-clicking a section shows a
status-bar hint instead of the rename dialog (facades/plans keep
free-form rename).

Geometry (`_section_marker_lines`, precomputed to literal mm): P1 tick
runs P1→P2 direction by `_SECTION_TICK_LEN_MM=1000`; P2 tick runs P2→P1 by
the same length. Letter tag offset `_SECTION_TAG_PERP_MM=160` toward the
facing side + `_SECTION_TAG_INWARD_MM=170` pulled back along the tick.
Placement compensations (`_SECTION_TAG_HALFWIDTH_MM=185`,
`_SECTION_TAG_DROP_MM=250`) keep the glyph on the offset side rather than
growing back over the line, since `Draft::Text` grows left-to-right and
upward from its baseline insertion point. **These constants are an
empirical fit, not closed-form** — tuned against real corrected files;
expect further nudging on new examples, adjust these knobs rather than
adding new correction terms. No `Justification` override (left at
default, matching the reference file).

`Draft.make_text()`'s placement-point kwarg name isn't stable across
FreeCAD versions — never pass a placement into the constructor; create
with `Draft.make_text([text])` then set `.Placement` immediately after.

Objects sit at `_Z_FLAT_MM + _Z_LINE_LIFT_MM` (same lift as Z0 line, drawn
on top of the plan image). Ticks are `_upsert_line`; letter tag is
`Draft::Text` via `Draft.make_text`, keyed by `_find_by_key_any` (same
`C2SKey` idiom, since `Draft.make_text` can't take a controllable internal
Name). `Draft::Text` specifically required — `TechDraw::DrawViewDraft` has
dedicated scale-aware support for rendering Draft Text/Dimension objects
as real vector text.

Emitted only when `page_template` is set **and** that plan has
`include_layout=True`; the section side has no independent gate.

## Origin/altitude annotations

Two `Draft::Text` annotations, formatted once in `project.
origin_text_lines(proj)` / `project.z0_altitude_text(proj)` so macro and
DXF outputs can't drift: next to each plan's north symbol (`E`/`N`/
elevation, one line per set field — elevation as `+/- 0.00 = <elevation>
m ü. M.`, same format as the Z0 line below), and above the Z0 Level line's
left end (`+/- 0.00 = <elevation> m ü. M.`, only when `origin_elevation`
set).
Sized at HALF the section letter tags' em (`_ANNOTATION_FONT_MM=1.75`mm =
5pt). In the macro they're `C2SKey`-keyed `Draft::Text` objects, on the
`Datum` layer, deleted together with their source fields.
`ScanArcExportDXF.FCMacro` appends `Z0Text` to every element's export
(found by C2SKey); plan origin texts ride along as Level children.

## Per-element opt-in and plan numbering

Numbering: plans start at 100, facades at 200, sections at 300, assigned
sequentially in **list order**, skipping any element with
`include_layout=False` (which instead gets a shared **900+** shelf range —
facade→section→plan order — so it still gets a distinct, stable filename
number without polluting the 100/200/300 sequences or appearing on any
Level label/`PlanNr`). `project.compute_drawing_numbers(proj)` computes
**fresh on every call, never persisted** — reordering + re-running updates
all numbers. Number becomes the Level's `Label` prefix and the second
field of `PlanNr` — but never the `PlanName` EditableText (always the bare
name).

**Manual override**: `drawing_number = N` (TOML-only, no GUI widget) uses
that number verbatim; `compute_drawing_numbers_from_lists` only advances
the auto counter for elements left on auto — one override never shifts
another element's number. No collision checking — the project author's
responsibility, same as naming.

In `cli.py`'s `run()`: `numbers = compute_drawing_numbers(proj) if
proj.page_template else None`; `file_stem = f"{n} {name}"` when numbering
is on. Recomputed fresh on every `run` (including `--only`).

**Renaming preserves a numbered filename's prefix**
(`_try_rename_metadata_only` swaps just the name portion). **Reordering
auto-renumbers cached PNG filenames, metadata-only**
(`gui._renumber_metadata_only()`, called from tree-reorder, include_layout
toggle, and file-load self-heal) — renames each mismatched cached PNG,
patches sections.json `filepath`, re-sorts the `images` array; zero
re-rendering. Guards mirror the rename path (no-op mid-batch/run; an entry
it can't fix is enqueued for normal re-render). Two backstops:
`_stale_export_names` flags a mismatched number prefix; `cli.py`'s
`_reconcile_numbered_filenames` does the same rename-and-patch on every
`run --only` merge (pure-CLI + background batches).

**Idempotent Level lookup uses `C2SKey`, not Label** — a renumber-triggered
relabel with Label-matching would create a duplicate Level, orphaning
traced content. `_find_by_label` adopts a pre-`C2SKey` document's objects
in place on first encounter.

## Metadata prefers existing BIM fields

`_set_str_props(obj, values)` sets onto whatever property with that name
already exists, only creating a custom `App::PropertyString` when nothing
fits: **Site** gets the address on native fields (`Site.Address`,
`Site.PostalCode`+`Site.City` via `_split_postal_city` — leading token
treated as postal code only if it contains a digit). **Building** keeps
`BuildingName` on its own native property; everything else becomes custom.
**Write-only decoration, not a data source** — `EditableTexts` are always
computed from `proj`/the element's name at generation time, never read
back; editing these BIM properties by hand in FreeCAD does not propagate
back (cloud2section remains the single source of truth).

## Building label

Arch **Building** `Label` = `proj.project_code` when set, else
`layout.project` (the `proj.name`-derived string). `project_code` keeps
the tree label short; not used in exported filenames.

## Georeference: LV95 origin, elevation, north orientation

Four optional `[project]` fields: `origin_e`/`origin_n` (CH1903+/LV95, m),
`origin_elevation` (m ü. M.), `north_deg` (azimuth of true north, degrees
**CLOCKWISE from project +Y** — careful: FreeCAD rotations and IFC
conventions are CCW; every consumer derives its own sign from this
definition). **Never printed as text** on the title block.

**Auto-detected georeferenced vs. not** (`project.is_georeferenced`,
`cli._project_bbox`/`_cloud_bbox`): a project's raw cloud bounding box NOT
containing the origin (LV95 magnitudes are always in the millions, so this
is unambiguous — no manual toggle needed) means the cloud is a real
CH1903+/LV95 export. Only then do `origin_e`/`origin_n`/`origin_elevation`
become an actual **translation applied to the raw cloud at load time**
(`cli._apply_transform`, in float64, before any float32 downcast — at LV95
magnitude float32 resolution is ~0.25 m, worse than the 5 mm default
`cell_size`, so this must happen before the point ever reaches
`projection.py`). A door-threshold-origin cloud (bbox contains the origin —
the classic project) keeps these three fields **pure annotation**, exactly
as they always were: zero effect on geometry or on `z_bottom`/`z_top`.
`cli.run()`/`probe()` refuse to render (`click.ClickException`) a
georeferenced cloud with no `origin_e`/`origin_n` set, rather than silently
render float32-corrupted garbage.

**`_cloud_bbox`'s E57 path must undo the scan's pose before deciding**: a
POSED e57 scan's declared `cartesianBounds` is in the scan's own LOCAL
sensor frame — before `header.rotation`/`translation` are applied — exactly
like `cartesianX`/`Y`/`Z` themselves. A real Cyclone Register 360 "geo"
export poses each scan into LV95 via a real ~2.68e6/1.25e6 m translation,
so its pre-pose local bbox is only a few dozen metres wide — trusting the
raw header numbers made an LV95-scale cloud look local-scale, silently
skipping the origin translation while `north_deg`'s rotation (see below)
still applied to the still-raw LV95-magnitude points, corrupting the
float32 preview/render (a real reported bug — confirmed against an actual
Cyclone "geo unstructured" export). `_cloud_bbox` now runs the declared
bounds' 8 corners through the same `pye57.E57.to_global` every actual point
read already goes through, rather than trusting `cartesianBounds` as-is.

**Mixed-frame clouds are rejected before they ever reach `is_georeferenced`**
(`cli._cloud_frame_mismatch`, called from `cli.run()`/`probe()` right
alongside the existing `_project_bbox`/`is_georeferenced` check, from
`gui.MainWindow._start_cloud_load` before `_resolve_cloud_transform`, AND
from `_add_cloud_paths` — checked against the prospective full cloud set
BEFORE the new cloud is appended to `self._state["clouds"]` and saved, so a
declined add never gets written to the TOML; catching it only later, at
the following `_regenerate_preview`, would still have saved the bad entry
first, so reopening the project would hit the same wall again before the
user ever read the warning): a
real user report imported one already-georeferenced (LV95) cloud alongside
one plain local (door-threshold) cloud in the same project. `is_georeferenced`
is decided from `_merge_cloud_bboxes`'s UNION of every cloud's raw bbox —
but a near-zero local bbox unioned with a millions-of-metres LV95 one
always CONTAINS the origin (that's exactly what the union of "near 0" and
"near 2.68e6" looks like), so the union reads as NOT georeferenced and
`resolve_world_transform` silently skips translation for every cloud,
including the one that actually needed it. That cloud's raw LV95
coordinates then reach the renderer completely unscaled, and the bug only
surfaced much later — confusingly — as `projection.py`'s "Grid too large"
once a reload (e.g. "Align to Building Axes", which recomputes the
transform from scratch on every commit) hit a merged extent spanning the
LV95-to-local gap. `_cloud_frame_mismatch` runs BEFORE that union ever
forms: it runs `is_georeferenced` on each cloud's OWN raw bbox
independently and flags a mismatch only when the results DISAGREE (some
clouds georeferenced, some not), naming one from each side and their raw
centres in the resulting error/warning so the mismatch is obvious
immediately, at import/load time, rather than as a cryptic grid-size
crash. Deliberately NOT a fixed inter-cloud distance check: two clouds in
the SAME (local) frame can legitimately sit however far apart a real site
survey needs — a scanner's own local frame can put its origin anywhere,
so nothing bounds "same site" at a fixed distance without false-
positiving on real projects (e.g. TestProject's own two E57 scans sit
~125 m apart, neither anywhere near world zero, and must NOT be flagged).

**`north_deg` is GUI-derived, never hand-typed**: incoming clouds are
north-aligned on import, so the GUI's "Align to Building Axes…" tool
(Process menu / `MainWindow._toggle_align_mode`) both (a) rotates the raw
cloud about local zero — for drafting convenience, so the building lands
axis-parallel — and (b) sets `north_deg` to that same angle, since a
georeferenced cloud's raw axes are already true-north-referenced before
that rotation. This rotation is applied in **both** the georeferenced and
not-georeferenced case, independent of whether translation applies
(`project.resolve_world_transform`). The `ProjectSettingsDialog` Site tab
has no "North" widget any more — only blank-able `QLineEdit`s for
E/N/elevation (blank = unset = key omitted; see "Smart paste" above).

The tool itself: a drag handle (`canvas.AlignHandleItem`) at local zero in
the top view — a cross, a line, and a round handle at a fixed screen-pixel
radius (`ItemIgnoresTransformations`, same zoom-invariant sizing as every
other canvas handle), starting at the project's CURRENT `north_deg` rather
than 0 (see `geometry.py`'s "Align to Building Axes handle" section for
why that alone is what makes re-entering the tool to refine an already-
aligned project compose correctly). Dragging it rotates the DISPLAYED
PREVIEW PIXMAP client-side for immediate feedback
(`canvas.TopViewCanvas.set_preview_rotation`) — no re-render, no data
touched, no waiting on any in-flight preview load — in the SAME on-screen
direction the handle itself sweeps (`geometry.align_handle_angle_deg`'s
dx sign is chosen specifically so a clockwise drag increases angle_deg,
matching Qt's clockwise-positive `setRotation`; a real user report on the
previous sign, which rotated the two oppositely, as if geared rather than
attached). Alongside the handle, `canvas.AlignGridItem` overlays a fixed
1 m × 1 m world-space reference grid over the preview, covering the whole
visible viewport (not just the loaded preview's own extent -- it keeps
filling the window on zoom-out too, via a deliberately huge boundingRect
+ drawing only `option.exposedRect`'s region each frame) -- unlike the
pixmap it never rotates (it's a plain sibling item, not a child, so the
pixmap's own `setRotation` never propagates to it), giving a stable
orthogonal reference to judge the drag against (real user request). A
numeric angle field plus two buttons appear in the status bar while the
tool is active: `_align_angle_field` mirrors the handle's angle live
(dragging updates it; typing an exact value into it moves the handle and
live-rotates the preview the same way a drag would — see
docs/gui-behavior.md's "Preview loading" section) — the handle alone gave
no way to enter an exact angle by hand (real user request).
**Align** commits the handle's angle to `north_deg` and triggers the
actual re-render (cancelling any in-flight preview load first rather than
silently queueing behind it); **Reset** commits `north_deg = 0` — the
WHOLE PROJECT's original, north-up orientation — the same way, rather
than merely reverting the in-progress drag back to wherever the session
started. Both go through `MainWindow._commit_align`. Triggering the
Process-menu action again while the tool is active cancels the session
instead of applying it. Changing origin_e/n/elevation, or committing an
alignment, after facades/sections/plans already exist is **warn-only**:
the local frame changed, those points are now stale, and the GUI says so
— it does not re-map them; re-pick by hand.

Despite no longer being hand-typed, `north_deg`'s *meaning* to every
consumer below is unchanged (still "azimuth of true north from project
+Y") — these all describe true north relative to whatever the model's local
+Y currently is, and never transform placed geometry themselves, so none of
them needed a logic change for this: the geometry is already rotated
upstream, in the point cloud, and the recomputed `north_deg` still correctly
describes true north's angle from the (now rotated) local +Y.

Consumers, all reading the same four fields:
- **Macro**: `Site.Elevation` (mm), `Site.Declination` (deg), and — when
  both E/N set — `Site.Latitude`/`Site.Longitude` (WGS84, converted via
  `project.lv95_to_wgs84`, shared swisstopo approximation) as guarded
  lines emitted only when set (`proj=None` stays byte-identical to
  goldens). `OriginE`/`OriginN` ride along as reference-only string props.
- **IFC** (`ifc_export._georeference`, when any field set): `IfcMapConversion`
  + `IfcProjectedCRS "EPSG:2056"` on the model context — E/N/height in map
  **metres** (`Scale=0.001` converts file's local mm), `XAxisAbscissa/
  Ordinate = (cos θ, sin θ)`, context `TrueNorth = (sin θ, cos θ)` (θ =
  `north_deg`). `IfcSite.RefElevation` in project units (mm);
  `RefLatitude/Longitude` from `lv95_to_wgs84`. Extra metre unit NOT added
  to the project's unit assignment (length stays mm). Passes
  `ifcopenshell.validate` clean.
- **Plan-datum north symbol** — see "Datum objects" in @freecad-macro.md.
- **Origin/altitude annotations** — see above.
