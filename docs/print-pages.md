# Print pages (TechDraw), georeference, drawing numbering

An element gets its own TechDraw page when the project has `page_template` set
(any truthy value) AND the element has `include_layout = true`. Without
`page_template`, the macro's per-element output is unchanged.

## TOML fields

Under `[project]`, all optional: `page_template`, `paper_size` (A3 default, or
A1), `project_code`, `project_title`, `project_street`, `project_town`,
`owner_name`, `owner_address1/2`, `owner_label` (default "Bauherr"; the party
ordering the plans isn't always the owner), `plan_type`, `drawn_by`,
`drawn_date`, `scale` (1:100 default, or 1:50).

- The template is the office's own for the paper size (`[office.templates]`,
  relative to the TOML, copied into `<files>/Office/` by the GUI) or else the
  bundled `Title_Block_A3/A1.svg` (`project::template_path`). New GUI
  projects write `"<built-in>"`; CLI `init` leaves it out.
- The bundled one is neutral: its company block is `OfficeName`,
  `OfficeAddress1/2`, `OfficePhone`, `OfficeEmail`, filled from `[office]`
  (blank without one). No office details in the code or the repository.
- `project_title` is separate from `name`, which drives file names.
- There is no project-level building name. `building` is per element and read at
  macro time, so `export macro` picks up an edit without a re-render. The Arch
  Building's native `BuildingName` is always written blank.

### Paper size

Changing it and re-exporting the macro swaps the SVG; TechDraw takes the page
size from it. Hardcoded per size in `freecad_macro.py`: the size in `PlanNr`,
and the DraftView position (`_DRAFT_VIEW_XY_BY_PAPER_SIZE`; the A1 one is worked
out by hand and not yet checked in FreeCAD).

## GUI: ProjectSettingsDialog

File → Project settings… (Ctrl+I). Edits are staged in `_pending`; Save merges,
closing any other way discards. Tabs: Project, Owner, Site, Drawing, Settings.
Saving re-renders only if cell size, transparent/dark, origin, elevation or
`north_deg` changed (never for `tile_big_png`). An origin or rotation change
also refreshes the preview and warns that existing picks are stale.

**Smart paste (Site tab)**: pasting "E N" or "E N altitude" into any of the three
fields fills all of them; apostrophes are stripped and numbers assigned by LV95
size (E ≈ 2.4–2.9M, N ≈ 1.0–1.4M). Elevation accepts "593.4m".

## SVG template fields (`freecad:editable`)

| Field | Source |
|---|---|
| `ProjectName`, `ProjectStreet`, `ProjectTown` | `project_title`, `_street`, `_town` |
| `OwnerLabel`, `OwnerName`, `OwnerAddress1/2` | owner fields |
| `BuildingName` | the element's `building`, blank if unset |
| `PlanName` | the element's bare name: never the number or building prefix |
| `PlanType`, `Scale` | `plan_type`, `scale` |
| `DrawnInfo` | "Gezeichnet von {drawn_by} {drawn_date}" |
| `PlanNr` | "{project_code} {number} {name} {paper_size} {scale}" |
| `OfficeName`, `OfficeAddress1/2`, `OfficePhone`, `OfficeEmail` | `[office]` company, address1/2, phone, email |

Texts are set directly, not with `freecad:autofill`: the macro runs unattended.

## Per-page SVG variants

TechDraw can't hide or rotate groups, so `template_svg.derive_page_templates()`
writes `<stem>_plan.svg` / `_elev.svg` into the sections folder; the source is
never modified. North sign (`NorthSign`): plans only, rotated by `north_deg`
(SVG is clockwise, so used directly). Scale bar: only the one matching `scale`.
A missing id or bad template degrades with a warning.

## Macro objects

- Pages live in one `Layout` group under Building, nested last. Only
  `<name> To print` (the user's drawing, created empty) is inside the Level.
- Page label = `PlanNr` with ":" → "-", so the PDF export gets a valid filename.
- `DrawViewDraft.Source` is a single link, NOT a list: a list raises a
  `TypeError` that can be swallowed, leaving the view empty.
- Set `X`/`Y` AFTER `page.addView(view)`: `addView` re-centres the view. They
  are absolute page coordinates from the bottom-left (A3 180/150, A1 390.5/297).
- Print formatting is set in its own try/except so it can't break the wiring:
  `LineWidth` 0.05 mm at 1:100, 0.1 at 1:50; `FontSize` 5.0 (prints 2.5 mm);
  `LineSpacing` 3.0. Each text's own size and spacing is ignored on the page.

## Section-line markers on plans

With `page_template` and the plan's `include_layout` on, its "To print" group
gets a 1 m tick at each end of every section with a page, plus the letter if the
name looks like "A - A".

- Sections are auto-named "A - A", "B - B"… by list position (GUI only,
  metadata-only); reorder to change a letter. Facades and plans are renamed
  freely.
- Tag offsets (`_SECTION_TAG_*`) were fitted to hand-corrected files: adjust
  those constants rather than adding correction terms.
- Letters must be `Draft::Text`. Create with `Draft.make_text([text])`, then set
  `.Placement`: the constructor argument varies between FreeCAD versions.

## Origin and altitude texts

`project.origin_text_lines` / `z0_altitude_text` feed macro and DXF alike: E/N/
elevation beside each plan's north symbol, and "+/- 0.00 = … m ü. M." above the
Z0 line when `origin_elevation` is set. Keyed objects on the `Datum` layer,
removed when the field is cleared.

## Plan numbering

- Plans from 100, facades 200, sections 300, in list order, counting only
  elements with a page. Others get 900+ so file names stay distinct; that
  number never shows on a label.
- Computed fresh every time (`compute_drawing_numbers`), never stored.
- `drawing_number = N` overrides one element without shifting others; no
  collision check.
- With numbering on, PNGs are "{n} {name}". Rename keeps the number; reorder
  renumbers files metadata-only (`_renumber_metadata_only`), with
  `_stale_export_names` and the CLI's `_reconcile_numbered_filenames` as
  backstops.
- Levels are found by `C2SKey`, not label: a label match would duplicate a
  renumbered Level and orphan its traced work.

## BIM metadata and Building label

`_set_str_props` uses an existing property if there is one, else adds a custom
string. Write-only: cloud2section stays the source, FreeCAD edits are not read
back. The Building label is `project_code`, else the project name.

## Georeference

Fields: `origin_e`/`origin_n` (LV95, m), `origin_elevation` (m ü. M.),
`north_deg` (true north, degrees **clockwise** from project +Y; FreeCAD and IFC
are counter-clockwise, each consumer converts). Never printed in the title block.

- **A cloud is georeferenced when its raw XY bounds miss the origin by over 1 km**
  (`project.is_georeferenced`). Only then are E/N/elevation applied as a
  translation, in float64 before any float32 cast (float32 is ~0.25 m off at
  LV95 size). Otherwise they are annotation only.
- `north_deg`'s rotation is baked into the cloud in both cases.
- `run`/`probe` refuse a georeferenced cloud without E/N.
- **Posed E57**: declared bounds are in the sensor's frame; `_cloud_bbox` applies
  the pose first, otherwise an LV95 export looks local and everything is wrong.
- **Mixed frames** (`_cloud_frame_mismatch`) are refused, deciding per cloud
  before bounds are merged: merged bounds of LV95 + local contain the origin and
  hide the error. Checked in `run`/`probe`, at preview load, and before a cloud
  is added. Not a distance check: same-frame clouds may be far apart.
- **Align to Building Axes**: a drag handle at local zero, starting at the
  current `north_deg`, rotates only the displayed preview, in the direction the
  handle moves, over a fixed 1 m grid. Align commits and re-renders; Reset
  commits 0 (the original north-up); choosing the menu again cancels.
- Changing origin or rotation after elements exist only warns: picks are not
  re-mapped.

**Used by**: macro (`Site.Elevation`, `Declination`, `Latitude/Longitude` via
`lv95_to_wgs84`); IFC (`IfcMapConversion` + EPSG:2056, `Scale = 0.001`,
XAxis = (cos θ, sin θ), TrueNorth = (sin θ, cos θ), project unit stays mm); the
plan north symbol; the origin/altitude texts.
