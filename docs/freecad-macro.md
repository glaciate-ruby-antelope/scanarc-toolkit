# FreeCAD macro internals (freecad_macro.py)

*Python names below (`*.py`, functions) refer to the old app at the git tag
`last-python`; the Rust code mirrors them (rust-cli/src, rust-gui/src).*


## Layout bands

Three bands (top view, bottom→top in Y):
1. **Plans** at real-world XY centre (cloud origin (0,0) → FreeCAD (0,0)).
   Multiple floors stacked (toggle visibility). Each carries two corner
   datums.
2. **Section datums + lines**: for each facade/section, two datum crosses +
   its section line (P1→P2 laid horizontal), all sharing one centreline;
   columns spaced by full datum-cross extent so crosses never overlap.
3. **Section images + Z0 Level line**: image sits above its Band-2 column
   (same X anchor). Floor (Z=0) at bottom, ceiling at top; a shared black
   `Z0 Level` line marks Z=0 across the whole row.

All images flat on XY at `_Z_FLAT_MM = -100.0`; datums/lines at the same Z;
the Z0 line and any marker text is lifted `_Z_LINE_LIFT_MM = 1.0` above so
it isn't hidden under an opaque image plane.

Layout constants (`_CROSS_OFFSET_MM=800`, `_GAP_BETWEEN_MM=1000`,
`_GAP_PLAN_MM=3000`, `_DATUM_ARM_MM=2000`) all scale with project size:
`scale = char_size / _REF_SIZE_MM` (clamped ≥ `_MIN_SCALE=0.15`),
`_REF_SIZE_MM=30000` (30 m) = scale 1.

The macro fits the view (`viewTop()`+ViewFit) only on the **first run into
a fresh document** — a re-run updates in place and preserves the user's
camera.

## BIM (Arch) hierarchy

```
Site
 └ Building (<project name or project_code>)
    ├ 10 Plans      (group, FolderPlans)    → one Level per plan
    ├ 20 Facades    (group, FolderFacades)  → one Level per facade
    ├ 30 Sections   (group, FolderSections) → one Level per section
    └ Layout        (group)                 → one Page per printed element
```

Groups are plain `App::DocumentObjectGroup` (only emitted for types
present); numeric prefixes exist so FreeCAD's alphabetical
"Add to group" menu lists them in order. `Layout` (only when
`page_template` set) is nested **last** so it sits at the bottom.

Each **element** is an `Arch.makeBuildingPart` **Level**, named after the
element, prefixed with its drawing number when `include_layout=True` (see
docs/print-pages.md). Plans get IfcType `Building Storey`; facades/sections are
generic Levels. Double-clicking a Level activates it — subsequent
Draft/BIM geometry files into it automatically.

Every Level holds **1 image (or a `<name>Tiles` group for an oversized
render, see docs/exports.md) + 1 datum object** (both crosses + section line
for verticals, both crosses + north symbol for plans, all one compound —
see "Datum objects" below).

## Naming (no underscores; labels use spaces)

- Level label = element name, optionally number-prefixed.
- Image label = `<name> Image`; Datum label = `<name> Datum`.
- Internal Names: alphanumeric only (`FWImage`, `FWDatum`); Z=0 line is
  `Z0Line`/`Z0 Level`. **FreeCAD silently `_`-prefixes an internal Name
  that starts with a digit** — every generated lookup goes through
  `_get_obj(name)`, which falls back to the `_`-mangled form (keeps
  upserts idempotent for elements named with a leading digit, e.g. plan
  `"1. OG"`).
- Arch containers (Site/Building/Levels — FreeCAD-assigned Names) are
  upserted by a hidden `C2SKey` custom property (`_find_by_key`, matches
  only objects with an `IfcType` property) — deliberately **not** Label
  matching, since a Level's Label can carry a shifting plan number.
  `_find_by_label` is a one-time migration fallback for older documents.

## Alignment guarantee

Facade/section datums are the plan's Datum A/B world points, rigidly
mapped into that section's frame — being rigid, `|A−B|` is identical on
plan and section, so **Move plan-copy Datum A → section's Datum A, Rotate
around A until Datum B aligns** lands the plan copy exactly on the
section's plane.

## Idempotency

Re-running updates existing objects in place, adds new ones, never
duplicates. Objects removed from TOML must be deleted by hand.
`run --only <name>` merges via `cli._merge_images()`, so processing one
section doesn't shift others.

## Macro structure — key helpers

- `_get_obj(name)` — digit-mangling-aware lookup; **always** use this, never
  `doc.getObject` directly.
- `_Progress` — `QProgressDialog` (no cancel; no-op headless/no Qt), stepped
  per element + setup/recompute. Same pattern lives in the bundled
  `ScanArcExportDXF`/`ScanArcExportPDF.FCMacro`.
- `_find_by_key(key)` / `_find_by_label(label)` — Arch container lookup
  (see Naming above).
- `_adopt_key(obj, key)` / `_set_str_props(obj, values)` — set `C2SKey` /
  batch metadata, preferring an existing property over a custom one.
- `_upsert_site/_building/_level/_group/_plane/_datum_pair/_line/
  _draft_view` — get-or-create the respective object type.
- `_nest(parent, *children)` — file children into a group via `addObject`,
  falling back to `Arch.addComponents`; container placements stay identity.

`import Arch` is wrapped in try/except — if unavailable, prints an error
and Arch upserts no-op (geometry still imports). `_ident(name)` (generator
side) strips a name to alphanumerics for FreeCAD-safe Names.

## Detecting a Level by `Proxy.Type`, not `TypeId`

**On current FreeCAD, `Arch.makeBuildingPart()` creates `App::
GeometryPython`, never the legacy `Arch::BuildingPart` TypeId** — the real
type only shows as `obj.Proxy.Type == "BuildingPart"`. Any script that
needs to find a Level/BuildingPart/Building/Site object by type must check
`Proxy.Type`/module, not `TypeId` — `freecad_macro.py`'s own lookups never
had this bug since they key off `C2SKey`/`hasattr(o, "IfcType")` instead.

## Datum objects merged into one per element

Each plan/facade/section's Datum A and Datum B are ONE `Part::Feature`
(`<name> Datum`, `_upsert_datum_pair`) whose Shape is a `Part.Compound` of
both crosses (4 lines + 2 vertices) — both centre vertices stay
independently snappable (required by the alignment workflow). Migration:
re-running against an older `.FCStd` creates the new object but leaves the
old `<name> Datum A`/`<name> Datum B` pair orphaned — delete once by hand.

Facade/section datums also carry the **section line** (P1→P2 laid
horizontal + two snappable endpoint vertices) in the same compound; the
macro emits `_remove_obj('<base>SectionLine')` to clean up the old
standalone object on re-run.

Plan datums additionally carry a **north symbol** at the project origin
(`north_deg` kwarg — 0.0 when unset): 100mm ring + needle, rotated
`-north_deg` about +Z (FreeCAD CCW-positive, `north_deg` clockwise from
+Y). Centre vertex at (0,0) doubles as the rotation point for orienting a
duplicated plan Level to north.

## Standard Draft::Layer set

Six `Draft::Layer` objects created unconditionally (get-or-create by
Label): `Datum`, `Line-dashed`, `Line-thin`, `Line-thick`, `Line-grey`,
`Annotations` (black except Line-grey `#C0C0C0`; Line-thick 6px vs 2px;
Line-dashed `DrawStyle=Dashed`). FreeCAD's own DXF exporter maps objects to
DXF layers via `Draft::Layer` group membership, not line style — hence
these exist. The four `Line-*` + `Annotations` start empty, for the user's
own traced content. `Datum` is auto-populated by cloud2section itself:
every datum cross, section line, `Z0Line`, and plan section tick-marks/tags
are moved onto it via `_assign_layer`.

## Bundled ScanArc FreeCAD utility macros (resources/*.FCMacro)

Standalone scripts (not the generated per-project `.FCMacro`) shipped
inside the package (`cloud2section/resources/*.FCMacro`, package data) —
must stay consistent with the layers/structure the generated macro creates
(grep the resources macros when touching a label/structure the generated
macro emits).

- **`ScanArcExportPDF.FCMacro`** — combines every TechDraw page into one
  ordered PDF. Suggested filename: `"YYYY-MM-DD <document>.pdf"` next to
  the `.FCStd` (or home folder). Silently hides any leftover
  `DrawViewImage` (pre-v0.24 documents) for the export, restores after.
- **`ScanArcExportDXF.FCMacro`** — exports each element's hand-traced
  content to its own DXF. Skips a completely empty Shape with an explicit
  "nothing is missing" message (distinct from the genuinely-invalid-shape
  skip). **Draft::Text export sizing**: `_true_size_texts` context manager
  temporarily multiplies each exported text's `FontSize` by its
  `ScaleMultiplier` (annotation-scale convention → true model-space size)
  for the `importDXF.export()` call, then restores it — the real target is
  mainstream CAD (ArchiCAD, Vectorworks, SEMA, AutoCAD), not a FreeCAD
  round-trip (re-importing into an annotation-scaled FreeCAD session will
  show oversized text — accepted tradeoff, by explicit user decision).
  Always excludes `Image::ImagePlane` (no exportable Shape).
- **`ScanArcLightDark.FCMacro`** — flips both transparent xray renders AND
  the user's own traced layers between light/dark ink. Images: any
  `Image::ImagePlane` whose PNG is monochrome + has alpha (checked via
  `QImage.allGray()`+`hasAlphaChannel()` — real-colour surface photos left
  alone) gets Shape Appearance set black/white. Loaded via `QImageReader`
  with `setAllocationLimit(0)`, not the bare `QImage(filepath)`
  constructor — Qt's default ~256 MB decode-allocation limit silently
  returns a null image (no exception) for any render past it, which a
  full-resolution plan/facade PNG routinely is, so the render used to be
  dropped from the switch entirely while small vector `Draft::Layer` lines
  (never routed through `QImage`) kept switching — confirmed against real
  project renders up to ~70 MB / ~98 Mpx, all silently rejected under the
  default limit before this fix. Layers: matches each standard layer's
  *current* `ViewObject.LineColor`/`ShapeColor` (a 4-tuple) against known
  theme-ink pairs and only flips a match — a user-customized layer color
  is left alone. Explicit user choice (two buttons), not automatic theme
  detection (FreeCAD theme APIs aren't stable enough to trust blindly).
  **One-way image limitation**: Shape Appearance re-tints via GL_MODULATE,
  a pure multiply of the baked texel by the material colour — it can
  darken any texture but never brighten one (`0 * anything` stays `0`).
  So switching an image TO a light background always works; switching TO a
  dark background only works for an image already baked white
  (`dark_background = true`, the project default since v0.55.0). An image
  deliberately rendered with `dark_background = false` (e.g. for a
  light-background/non-FreeCAD target) can't be brightened live —
  `_baked_ink_is_white` samples pixel `(0, 0)` (the tone-mapper bakes one
  flat ink value into every pixel regardless of alpha, so any pixel's grey
  channel is the whole image's ink) to detect this case up front and
  leaves those images untouched with an explanation in the result dialog,
  instead of silently doing nothing.
- **`ScanArcTrim.FCMacro`** — the Sketcher's "Trim edge" for Draft
  linework (Draft has no equivalent: Trimex only shortens/extends from an
  end, Split needs manual points). A modal click tool (view
  `addEventCallback`; Esc/right-click/re-running the macro ends it): the
  clicked piece of a Draft line/wire/rectangle/polygon/circle/arc is
  removed between its nearest crossings with every **visible** object
  (user decision: all visible, not just the active Level; "visible" = the object's own Visibility, plus only App::Part-style GeoFeatureGroup parents -- a plain group/Level/layer's own flag is often False while its members show, and checking it once made every real drawing look empty) plus the same
  wire's own non-adjacent segments; no crossing on a side = trim to that
  end, none at all = delete. **Speed**: only the nearest crossing on each side
  matters, so `_nearest_cuts` walks outward from the clicked edge and stops
  there (never all edge pairs: n squared OCC sections took seconds on a
  200-segment polyline); straight-straight crossings are computed directly
  (`_line_hits`, matching `edge.section()` incl. touches and collinear
  overlaps), OCC only for arcs. Checked against the old full search on 1008
  random cases (identical results). Cutters are flattened onto the target's Z
  (plan-view crossings); containers (`Group` holders) are skipped as
  cutters since a BuildingPart's shape repeats its children. Survivors are
  NEW Draft Wires/arcs (consecutive straight segments → one wire) carrying
  the original's view style and the same groups/Level/Draft layer; one
  transaction per trim. **Recomputes only the new pieces, never the whole document** — a full `doc.recompute()` re-ran every TechDraw `DrawViewDraft` (Python SVG export) per click: seconds per trim on a real drawing, and FreeCAD segfaulted inside it (GC in `DrawViewDraft::execute`) during a fast series of trims; pages refresh on the user's next Recompute. Clicks are also never queued: one trim at a time (`busy`/`pending`), a click during a trim is dropped, so a trim can't start re-entrantly while Draft/TechDraw spins the event loop. Group/layer parents are found by scanning the
  document, not `obj.InList` — a Draft layer's hidden `Group` link doesn't
  appear in its members' InList (verified, FreeCAD 1.1.4). Refuses objects
  something else is built from (wall base wire, clone source), non-flat
  targets, B-splines/ellipses, and disconnected multi-part shapes. The
  trim runs via `QTimer.singleShot(0)` so FreeCAD's own click-selection
  never touches the just-deleted object. Geometry core (`trim_at`) is
  GUI-independent; exec the file with `_SCANARC_TRIM_NO_AUTORUN = True` in
  its globals under `FreeCADCmd` to test it headlessly.
  Global placement is computed by walking `getParentGeoFeatureGroup()`,
  not `getGlobalPlacement()` (deprecated in FreeCAD 26.3, removed in 27.2).
- **`ScanArcToDraftLines.FCMacro`** -- replaces each selected shape by one
  Draft line per straight edge, one Draft arc per circle edge; keeps style,
  layer and Level; same refusals and recompute-only-new rule as Trim. Idea
  from ChrisCrusoK's forum macro (thread 93252, after Tom's FCB Lounge
  course); written anew because his post has no licence: keep the credit
  in the header, never paste his code in.
- **`ScanArcSurfaceToSpace.FCMacro`** (renamed from
  `ScanArcMakeSpaceFromPolyline.FCMacro` in v0.62.0) — not tied to a
  cloud2section project (no `sections.json`/layout consumed): extrudes the
  selected closed `Draft::Wire`/`Draft::Rectangle` into an `Arch::Space`,
  first asking which mode to run in — "Room name + area only" or "With
  materials" — then prompting for Room number (→ `Label`/IFC `Name`), Long
  Name (→ IFC `LongName`), and two optional fields, Room height and Floor
  level (asked in that order so an omitted Floor level never leaves a gap
  before it — each simply contributes nothing, to the label AND the
  geometry, when left blank). Room height sets the extrusion `LengthFwd`
  (mm), defaulting to the previous fixed 2400 mm; Floor level offsets the
  extrusion's Z placement (mm) relative to the sketch's Z=0. Both also
  render as German label lines on the Space's `ViewObject.Text` —
  `Raumhöhe 2.40 m` and `OK. Boden +0.15 m` (`±0.00 m` for exactly zero) —
  appended after the fixed `$label`/`$longname`/`$area m²` lines, only when
  given.
  In "With materials" mode only, three further optional fields —
  Bodenbelag, Deckenbelag, Wandbelag (floor/ceiling/wall covering) — are
  asked and, when given, both written to the Space's native
  `FinishFloor`/`FinishCeiling`/`FinishWalls` data properties and appended
  as their own label line each — `B`/`D`/`W` (first letter only, so the
  line stays short), same "nothing when left blank" rule. The mode
  prompt exists because FreeCAD's Space `Text` is a fixed list of strings
  with no native per-line visibility condition — an empty `FinishFloor`
  only blanks out a `$floor` placeholder mid-line, it doesn't drop the
  line, so there's no way to always ask for all three fields and have an
  unused one quietly disappear; asking up front, and only prompting for
  (and ever emitting a line for) the fields the chosen mode calls for, is
  the macro's own substitute for that.

**File > Update FreeCAD Tools** (rust-cli/src/fcmacros.rs) installs the
ScanArc button bar add-on (resources/freecad-addon, with the macros copied
into its `macros/`) as `<data root>/v*/Mod/ScanArc`, replacing that folder
whole, and writes every bundled tool into each FreeCAD macro folder that
exists: `MacroPath` from each `user.cfg` (FreeCAD's own setting, so no
guessing) plus the default `<data root>/v*/Macro` folders. Rules:
- Add-on code lives in `ScanArcTools.py`; `InitGui.py` only imports it:
  FreeCAD execs InitGui so that its functions can't see its own top-level names.
- The bar is a Global custom toolbar (`BaseApp/Workbench/Global/Toolbar/ScanArc`,
  rewritten at each start): a workbench manipulator can only add to existing
  bars, not make one.
- A new tool needs a row in `_TOOLS` and an icon; a test checks both.
- Default shortcuts (`Accel`): Q = Trim (user's choice; Sketcher's "Q, S"/"Q, P"
  do not block it, tested), the rest "X, ..." (no FreeCAD 26.3 shortcut starts
  with X). Users change them in Tools > Customize > Keyboard.
- Tested in FreeCAD 26.3 offscreen with a throw-away `FREECAD_USER_HOME`
  (data then sits directly in it, `Mod/` at its top); switching to BIM hangs
  offscreen (its welcome dialog), use Draft/PartDesign/TechDraw.
- Paths from `$HOME`, never `XDG_*`: inside our Flatpak those are our sandbox.
- The Flatpak needs `--filesystem=~/.var/app/org.freecad.FreeCAD`: `host`
  does not show other apps' `~/.var/app`.
- Never delete: a retired name (`ScanArcMakeSpaceFromPolyline`) stays.

## Per-machine path remap

The `.FCMacro` embeds **absolute** paths (element images, print-page
template) resolved at generation time — `__file__`-relative was tried and
abandoned (FreeCAD Flatpak resolves `__file__` to its sandbox Macro dir).

`_upsert_plane`/`_upsert_page` call `_resolve_path(path)`: if the embedded
path exists, unchanged; else reads `~/.config/cloud2section/path_remap.json`
(machine-local, never part of the project) — a JSON list of `{"from":
"<old prefix>", "to": "<new prefix>"}`, tried in order, first substitution
that exists on disk wins. A longer/more-specific override must be placed
before a general one. A stale rule is inert once the macro is regenerated
with a matching path, not wrong — safe to leave permanently.

`_upsert_plane` returns `None` (leaving any existing ImagePlane untouched)
when a path is unresolvable even after remap.

Macro-only concern — DXF references images relative to the DXF file (or by
basename for the split); IFC's texture URL is relative too. Neither embeds
an absolute path.

### Archiving a saved `.FCStd`

`Image::ImagePlane.ImageFile` is a FreeCAD **embedded file property** — PNG
bytes are copied into the `.FCStd` zip on save, not just linked. Moving/
archiving a `.FCStd` on its own (without re-running the macro) is safe —
reopening still shows every image even if the original project folder is
gone. Path-remap only matters when you *re-run the macro* against a
relocated document later.

## Page background image + Print Frame: removed

Both `<name> Page Image` (`DrawViewImage`) and `<name> Print Frame` were
removed by user decision — pages hold only the title block + live
DraftView. The macro emits `_remove_obj` for both per page element, so an
older document self-heals on re-run instead of orphaning them.

Empirically confirmed TechDraw facts (FreeCAD 1.1): `DrawViewDraft` centres
its rendered content bbox at the view's `X`/`Y` (world coords aren't
anchored); a page paints Views in `page.Views` list order, and
`removeView`+`addView` re-appends (`_upsert_draft_view` always
remove+re-adds); `DrawViewDraft` renders hidden source-group children
(Visibility ignored on page); `Image::ImagePlane` can never appear on a
page (Draft's `get_svg` has no raster branch).
