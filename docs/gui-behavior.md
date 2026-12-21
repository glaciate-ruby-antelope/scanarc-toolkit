# GUI behaviour (gui*.py + canvas.py)

*Python names below (`*.py`, functions) refer to the old app at the git tag
`last-python`; the Rust code mirrors them (rust-cli/src, rust-gui/src).*


This is also the specification for the Rust GUI: every "must" and "never"
below has to survive the port. "Why" lines come from real bugs.

## Layout

- Left sidebar: **Clouds** as one header line ("Clouds (n)", "Add point
  cloud" button), folded by default; it is forced open while there is no
  cloud or one is missing, and the header shows "n missing" in red.
  **Elements** fills the rest: filter field, tree with roots
  Plans/Facades/Sections (a plan's regions nest under it), add buttons
  below; remove by right-click or Delete. No drag reorder while filtering.
  The filter row is laid out right to left so it never asks for more than
  the panel's width (a resizable panel grows to fit, frame after frame).
- Empty areas stay empty: no hint text (the Add buttons are enough).
- Right: **Parameters** panel (resizable, shown only while an element is selected, never on the Panorama
  tab, where the left panel holds the panorama tools) with foldable
  groups General / Geometry / Render. Width, folded groups and the clouds fold are kept in `gui.json`
  (egui memory is not persisted).
- Middle, tabs on top: **Plan** (top/XY), **Elevation** (side/XZ),
  **Panorama** (docs/panoramas.md). No station list: stations are
  reached by their blue circles or Space. The Plan tab shows no stations
  (user's wish), but a north sign (`style::north_sign`) in its top right corner: true north from
  `north_deg`, turning with the preview while aligning.
- A canvas that changes size (Parameters panel opening on select, window
  resize) keeps its drawing in place, anchored top left; only Fit re-centres.
- Colours (docs/ui-review.md): selection and progress blue (`style::ACCENT`),
  measurements only in survey yellow (`style::SURVEY`, web `--survey`),
  stations as white discs with a blue ring, red only for failures.
- Tabs: Ctrl+1 Plan, Ctrl+2 Elevation, Ctrl+3 Panorama, matched by the
  physical key too (AZERTY's top row types & e " without Shift).
- Background work (activity.rs, activity_ui.rs): ONE status-bar indicator at
  the right: the task's name ("Preview", "Rendering Nordfassade", "Export
  DXF", "Paused: ...", "3 queued") and a long thin bar, no percentage (the
  bar says it). No "n of m" counter (user found it confusing beside the
  queue). When idle it keeps the last result ("Exported DXF", red "...
  failed") until the next task. Click (or Process > Show Activity): the
  Activity panel with only Rendering (the element(s) now, bar, Cancel,
  Pause) and Queued (plain list: elements, then exports). No history or
  durations. When all is done: "All done.", failures in red, and each
  export with its path relative to the .toml. That summary is cleared when
  work starts after 2 s of quiet. Same words however the work started.
- Modals (questions, web export code) close ONLY through their buttons:
  never `Modal::should_close()` (backdrop click, Escape). A stray click once
  answered "No" to "Images too big for CAD" during a render.
- File choosers get the main window as parent (`ParentWindow`, rfd
  `set_parent`, built on the window thread) so the desktop keeps them on top.
- Process menu, one verb per kind: Render All Images Again, Render <name>
  Again, Rebuild Preview, Convert Panoramas Again; then Pause/Resume
  Background Work (SIGSTOP/SIGCONT of the subprocess group; the preview
  thread waits in its cancel check; nothing new starts) and Cancel Running
  Task (what runs stops; out-of-date images wait for the next change or
  Render; a cancelled conversion waits for Convert Panoramas Again).
- Order of work (`activity::may_start`): preview, then panorama
  conversion, then renders, then exports; one heavy task at a time (memory).
  Render asked while the preview or panoramas work is queued, not refused.
  A render counts elements by the CLI's "finished NAME" lines
  (`C2S_PROGRESS`, set by `Proc::spawn`): a streaming group announces all
  its members first.
- Every file chooser goes through `App::pick`. While one is open the window
  is greyed out; after 2 s a "Waiting for the file chooser" note with Cancel
  shows, so a chooser that never appears cannot lock the app.
- Splitter styles are set on each QSplitter, never on QMainWindow: a style
  sheet on an ancestor breaks the grey placeholder palettes.
- Window title: "ScanArc toolkit - <name>.toml". Geometry kept in QSettings;
  1400×860 on first run.

## Menus

- **File**: New / Open / Save / Save As / Close Project / Add Cloud…
  (Ctrl+Shift+O) / Project settings… (Ctrl+I) / **Export ▸** (DXF… / IFC… /
  FreeCAD Macro Ctrl+E / Images… / Web… / View as JPG Ctrl+J) / Update FreeCAD Tools… / Quit
- **Edit**: Undo (Ctrl+Z) / Redo (Ctrl+Shift+Z) / Copy (Ctrl+C) / Paste
  (Ctrl+V) / Duplicate
- **Process**: Process all (Ctrl+R, `--jobs 0`) / Process selected
  (Ctrl+Shift+R, sequential) / Regenerate Preview / Align to Building Axes…
- **Window**: Show Log (Ctrl+L) / Project Information / Appearance (Follow
  System, Light, Dark) / About

## Look

- Straight corners everywhere (user's wish): widget, window, menu and card
  radii are 0 in `style.rs`; keep any new frame or painted box square.

## Light/dark appearance (`theme.py`)

- Follows the desktop setting live on GNOME and KDE via the
  xdg-desktop-portal `color-scheme` key (readable in the Flatpak). If Qt says
  `Unknown`, `theme.py` reads the key over QtDBus. Override stored as QSettings
  `appearance` = `auto|light|dark`.
- Qt does not recolour widgets itself: light = the palette Qt started with,
  dark = Fusion dark with placeholder/tooltip roles fixed.
- On a switch, re-set every style sheet (they resolve `palette(...)` once) and
  let the grey "ghost" fields re-apply their own palette.
- The preview is kept as white ink with density in alpha (`LA`) and tinted at
  display time (`pil_to_pixmap`); a switch swaps the pixmap in place, without
  re-rendering. Old opaque cached previews are converted on load.
- Independent of the project's `dark_background`/`transparent_background`.

## Undo/redo

Deep-copied snapshots of `self._state`. Every change goes through
`_mark_dirty()`; after 500 ms of quiet, one undo step is pushed. Max 50; reset
on open/new. Undo does not enqueue renders (accepted; the export staleness
check catches missing names).

## Parameters panel

- Editable only for exactly one selected element; otherwise a placeholder page.
- Labels share one fixed width. Two decimals (pixel size: three), always "."
  as separator. Overrides have a "✕" that blanks them to the project default.
- A blank, unfocused override shows the effective default in grey; arrow keys
  start from it. `_OptSpinInt`'s blank value is `minimum - 1`, so `0` is real.
- Groups: General (Building, Name, Include layout), Geometry (points or
  Z, cut height, depths), Render (mode, cut line px, Render from).
  Plans: Cut height ("Add cut line" when none, "x" removes it), Cut line px
  shown once a cut exists.
- Fields: facades — render mode. Sections — depth in front (`w_front`), depth
  behind (`w_back`), render mode, point size cut (`cut_point_size`, blank = 1,
  `0` = no cut line). All — Building, Name, Include layout (new elements drawn
  in the GUI start checked; the TOML default is false).
- Render mode lists only `xray`/`surface`, showing what will really render.
- No per-element slab depth, depth layers or pixel size: old `slab_depth`
  becomes `w_back`.
- Cell size, transparent/dark PNG and tiles are in Project settings > Settings.
  The cell-size combo shows the closest preset but must not write it back on
  refresh, so opening the dialog never changes an unusual value.

**"Too big for CAD" prompt** (`_maybe_offer_tiling`): with `tile_big_png` off,
after a foreground Process and before macro/DXF/IFC export (not images), if a
render would be lossily downsampled, offer to enable tiles. Yes: set it, save,
tick the open dialog, re-export the macro after a Process run. No: remembered
per (project, image) for the session. Never from the background queue.

## Files and clouds

- **sections.json paths are absolute**; a PNG missing there is looked up by
  name beside sections.json (`run::relocate_images`). Without it, opening the
  project from another computer re-rendered everything.
- **Missing cloud**: red row, right-click → Re-link…. `_ensure_clouds_present()`
  prompts before any cloud read and aborts if one is still missing.
- **Cloud paths** are stored relative to the TOML; absolute only with no TOML
  yet or no relative path. Save As re-relativises.
- **Drag and drop**: a `.toml` opens (unsaved prompt first, wins over clouds in
  the same drop); clouds are added with one preview regeneration. Canvases must
  opt out of drops on view and viewport, or the scene swallows them.
- File dialogs use the xdg portal chooser (`QT_QPA_PLATFORMTHEME` set in
  `main()`), append `.toml`, remember the last folder.

## Clouds panel

- One flat row per cloud: name (stretches) · point count in millions. The
  header is visible so the divider can be dragged;
  `setStretchLastSection(False)` is required or names get cropped.
- Counts come from `_PointCountWorker`, never the GUI thread. Labels update in
  place (no tree rebuild, which would lose the selection). Every queried path
  gets a cache entry, even a failure, so it isn't queried forever.
- Right-click (selects the row first if outside the selection): Re-link…,
  Remove (one confirmation). Re-linking several asks for the first file, then
  matches the others by filename in that folder; unmatched ones keep their path
  and are reported.

## Navigation (both canvases)

- **Mouse wheel zooms** around the cursor, 1.15× per notch, using Qt's delta as
  delivered (user's choice: no natural-scroll correction, like panoViewer).
  **Pinch zooms** (native gesture). **Two-finger scroll pans**;
  Ctrl+two-finger zooms.
- **Wheel vs trackpad: scroll phase only** (`_is_trackpad_scroll`). Never the
  device (Wayland tags the mouse as TouchPad) and never `pixelDelta` (high-res
  wheels send it too). `CLOUD2SECTION_DEBUG_INPUT=1` logs events.
- **Pan**: right- or middle-drag; Shift+left on empty canvas (not in draw
  mode); plain left-drag on empty canvas after `startDragDistance()`, so a
  click still deselects. An item under the cursor keeps its own drag.
- Zoom is clamped to 0.15×–40× of the last `fit_view()` scale.

## Canvas items

- Handles, triangles and labels keep their screen size
  (`ItemIgnoresTransformations`); lines, rectangles and bands scale.
- **`FacadeItem`**: facade = line + triangle + P1/P2 handles; section = filled
  rectangle + front/back handles. Body drag moves both points; clicking the
  triangle reverses P1/P2. New sections get `w_back = 1.0` so the back handle is
  reachable.
- **`_uvn` = `u_hat × ẑ` = `(uy, -ux)` must match the CLI's camera side (+w).**
  It regressed once; do not flip `n`. The triangle icon points at `-n`, display
  only. Change together with `cli._vertical_bounds` (docs/xray-algorithm.md).
- Shift while drawing: horizontal/vertical. Shift while dragging a handle: keep
  the line's angle.
- **`PlanBandItem`**: horizontal band with top/bottom handles. A region's band
  is purple, limited to the region's X width, editable in Z only.
- **Cut line** (side view, selected plan or region only): ink-coloured line
  across the band with a grip and "cut N m"; drag it vertically. Handles win
  over the line. `App::edit` runs `keep_cuts_inside` after every plan edit,
  so floor/ceiling changes push the cut along. New plans and regions get
  `cut_z` halfway (`add_cut_lines`); older plans get it from "Add cut line".
- **`PlanRegionItem`**: rectangle with two opposite-corner handles, body drag,
  and a rotate handle above the top edge while selected. `boundingRect()` must
  include the rotate handle or it stops receiving clicks. Compute the angle in
  WORLD space (the scene flips Y). Changing the angle must keep the size: always
  go through `_resized_corners_for_angle`/`set_angle`.

## Plan regions

- Region items exist only while their plan is selected, in both views.
- A selected region is `_selected_region = (plan, region)`, separate from
  `_selected_key`, which stays on the plan: a region has no render job.
- Region props: Name, Floor Z, Ceiling Z, Cut height (blank = the plan's,
  only if it lies in the region's Z range), Angle. New regions take the plan's Z
  range. Angle field and rotate handle update each other and the side band.
- Region rows can't be dragged (the reorder code assumes integer indices).

## Progress, cancel, editing while rendering

- Nothing is modal. Two status-bar pairs: cloud loading
  (`_load_progress_bar`/`_load_cancel_btn`) and everything else
  (`_activity_*`: Process, background queue, export). Only one is visible.
- The bar is determinate when output has `NAME: streaming NN%`
  (`_last_stream_percent`). Never repeat the percentage in the status text.
- Cancel asks first, then stops whichever activity runs.
- `_start_cloud_load` stops and requeues a running background batch.
- During Process only starting another render/export is disabled; editing
  continues. `_run_launch_dirty` (snapshot at launch) keeps a name edited
  mid-run dirty.

## Log window

- `milestone_start/_end(key, text)` stamp time and elapsed (monotonic clock).
- Append through a cursor on the document, never the widget's own cursor: a
  click moves that one and later output lands mid-text.
- Autoscroll only if the view was at the bottom before the insert, with
  `ensureCursorVisible()` on a temporary cursor, restoring the user's. Never
  `setValue(maximum())`: `maximum()` is stale right after an insert.

## Starting renders

- The desktop app starts its own binary with `--cli` for `run` and
  `export macro|dxf|ifc|images`. Never guess a script path.
- Connect `errorOccurred`, or a failed start leaves the progress bar stuck.
- Cancel must kill the whole process group: `CLOUD2SECTION_GUI_SUBPROCESS=1`
  makes the child call `setsid()`, `_kill_process_tree` uses `killpg` and then
  `waitForFinished(2000)`. Killing only the child orphans its workers.
- Quitting or closing the project (Ctrl+W) during a render does not ask
  (user's wish): it cancels everything; only unsaved edits ask first.

## Preview (top/side)

- Cached in the sections folder (`preview_top.png`, `preview_side.png`,
  `preview_meta.json`), keyed to the ordered, resolved cloud files. Opening a
  project reads the cache only; "Regenerate Preview" reads the clouds.
- Loading is non-modal. `CloudLoader` streams per file, two passes, and never
  holds more than one unit; E57 scans above `_STREAM_E57_CHUNK_PTS` are split.
  pye57 readers can't seek, so `CloudUnitReader` reads forward and reopens per
  pass. Accepted cost: every file is read twice.
- **Cancelling is cooperative, never `QThread.terminate()`** (it froze or
  crashed the app). Handlers ignore signals from a loader that is no longer
  `self._loader`. Shutdown waits at most 2 s.
- `pil_to_pixmap` copies the QImage and caps the texture at 8000 px, scaling
  the item back up so coordinates are unaffected.
- The draw preview reuses one item (`setLine`/`setRect`) and is removed before
  the `*_draw_requested` signal: remove+add per move crashed.
- **Align tool**: status-bar angle field, Reset and Align buttons. Field and
  handle update each other, with signals blocked to avoid recursion
  (docs/print-pages.md, Georeference).

## Background render queue

- Every element change calls `_bg_enqueue(name)`; after 3 s the dirty names run
  as one `run <shadow> --no-macro --only …`. `_mark_dirty` itself is not hooked.
- The shadow TOML `.{stem}.autogen.toml` sits beside the real one, which is
  written only on explicit save (gitignored, deleted on shutdown).
- Skips silently when unsaved, loading, another run is active, or clouds are
  missing. Temporary reasons re-arm the timer; others wait for the next edit or
  save.
- Failure: names go to `_bg_failed`, no retry until edited.
- A foreground run cancels and requeues the batch first. It also uses
  `--no-macro`: the macro is only written by Export or the plain CLI.
- On load, stale elements are enqueued. Geometry tolerance is 1e-4 m, not
  tighter: the TOML has four decimals.
- "Include layout" alone never re-renders: only the image's number changes,
  and `Session::renumber` renames the PNG in place (after the running render,
  if one runs).
- Rename is metadata-only when possible (PNG, sections.json, layout column);
  otherwise re-render.
- Replaced PNGs and their sidecars are deleted by `cli._cleanup_replaced_pngs`
  and, on element delete, `_drop_render_metadata`. Files never in sections.json
  are left alone.
- `main()` silences Qt's harmless Wayland text-input warnings.

## Tree

- Drag reorder within a category only. FreeCAD does not reorder objects in an
  already open document.
- Extended selection. Use `itemSelectionChanged`, not `currentItemChanged`.
  Multi-delete goes by descending index in each category.
- Right-click Duplicate (`Session::duplicate`) appends the copy at the end of
  its list, so no other element is renumbered or renamed (traced work in
  FreeCAD follows names). Sections take the next letter; others get
  "<name> copy", a name no element uses even on another building. A fixed
  `drawing_number` is not copied.
- Ctrl+C / Ctrl+V (also in the right-click menu) copy the selected elements
  as they are then and paste them exactly like Duplicate (`Session::paste`).
  egui delivers these as `Event::Copy`/`Event::Paste`, not keys. Ctrl+C puts
  "ScanArc toolkit elements: <names>" on the system clipboard; Ctrl+V pastes
  only while that text is still there, so text copied elsewhere since never
  pastes old elements.
- No "Generate" button: the queue and staleness check converge by themselves.

## Duplicate element names

Names collide on `project.name_key` across all three kinds
(`_name_conflicts`). Name field: live red warning plus one message per name on
commit; while colliding, nothing is rendered (it would overwrite the other PNG).
The tree rename dialog refuses. The CLI prints a `[WARNING]`.

### Same name on different buildings

The check uses the identity (`qualified_names`, `_rid`): when a name repeats,
elements with a Building become "<building> <name>". The tree shows every
element with a Building that way (`_tree_text`, display only). Identities are
derived, so one edit can rename another element: `_ids_snapshot` before and
`_reconcile_ids` after every name/building edit or delete, metadata-only where
possible. In FreeCAD this leaves the old Level behind, so set names before
tracing.

## Per-element Building field

Print-page text (`BuildingName`), and part of the identity only when the name
is shared. Its own `building_changed` signal; never re-renders unless that
identity rename can't be metadata-only.
