# GUI architecture (gui.py + canvas.py)

## Layout

```
MainWindow:
  MenuBar: File | Process
  QSplitter(Horizontal):
    Left: sidebar `side_split` — QSplitter(Vertical, min 320px, not collapsible),
    three independently resizable bordered QGroupBox blocks:
      "Clouds"     — QTreeWidget (one flat leaf per project cloud;
                     see "Clouds panel" below) + [Add point cloud] BELOW it,
                     left-aligned
      "Sections"   — QTreeWidget (roots Plans, Facades, Sections; a plan's
                     own regions nest under it), then context buttons BELOW
                     the tree ([Add plan][Add region] or
                     [Add facade][Add section]) -- no delete button; remove
                     via right-click "Remove" (context menu) or Delete key
      "Parameters" — QScrollArea(_AutoStackedWidget — props forms)
    Right: QTabWidget (tabs at bottom):
      Tab 0 "Elevation View": SideViewCanvas (XZ elevation X-ray)
      Tab 1 "Plan View":      TopViewCanvas (XY top-down X-ray)
  StatusBar
```

Sidebar stretch: `0` Clouds / `1` Sections / `1` Parameters
(`setSizes([160, 340, 340])`). Both `_h_split` and `_side_split` get
`setHandleWidth(10)` + hover-highlight stylesheet **set on each QSplitter
directly, never on QMainWindow** — a stylesheet anywhere in the ancestor
chain can push descendants onto the CSS paint path, which has quirks
around `setPalette()` calls elsewhere in the app (e.g. the grey
placeholder text on blank override fields).

## Menus

- **File**: New / Open / Save / Save As / Close Project / Open Cloud
  (Ctrl+Shift+O) / Project settings… (Ctrl+I) / Quit.
- **Edit**: Undo (Ctrl+Z) / Redo (Ctrl+Shift+Z).
- **Process**: Process all (Ctrl+R, `--jobs 0`) / Process selected
  (Ctrl+Shift+R, sequential) / Regenerate Preview.
- **Export**: Export DXF… / Export IFC… / Export FreeCAD Macro (Ctrl+E) /
  Export Images… — see @exports.md.
- **Window**: Show Log (Ctrl+L) / Project Information (non-modal, read-only
  summary, refreshed on every open) / Appearance (Follow System / Light /
  Dark) / About.

## Light/dark appearance (`theme.py`)

The UI follows the desktop's light/dark setting live, on both GNOME and
KDE: both publish it through the same xdg-desktop-portal key
(`org.freedesktop.appearance color-scheme`), which Qt reads under the
`xdgdesktopportal` platform theme `main()` selects and reports via
`QStyleHints.colorScheme()` / `colorSchemeChanged`. The key is readable
from inside the Flatpak sandbox with no extra finish-args. If Qt reports
`Unknown` (e.g. a user-overridden `QT_QPA_PLATFORMTHEME`), `theme.py`
reads the portal key itself over QtDBus.

Qt does **not** recolour the widgets on its own -- the palette still comes
from the GTK theme (light Adwaita) either way -- so `ThemeManager` sets it:
light = the exact palette Qt started with (unchanged look), dark = Fusion's
dark palette with placeholder/tooltip roles fixed up. Window > Appearance
can force Light or Dark (QSettings key `appearance`: `auto`|`light`|`dark`).

Two live-switch gotchas handled there: widgets with a style sheet resolve
`palette(...)` once at polish time, so every sheet is re-set on a switch;
and `_OptBlankMixin`'s grey "ghost" palette is a widget-own palette that
does not re-resolve on an app palette change, so it re-applies itself on
`ThemeManager.changed`. The project's `dark_background`/
`transparent_background` PNG ink settings are independent of it.

**Canvases follow the theme too** (`_CloudCanvas.set_dark`, connected to
`ThemeManager.changed`). The top/side preview is kept in one canonical
"light" form -- white ink, density in alpha (an `LA` image, i.e. rendered
for a dark background): `CloudLoader` converts the streaming renderer's
dark-on-white output with `canvas.preview_light_ink` (exact: alpha = 255 -
grey), and that's what `preview_top/side.png` now caches; an older cached
opaque preview is converted the same way on load. `pil_to_pixmap` then
applies the `ScanArcLightDark.FCMacro` trick at display time: multiply the
white ink by the tint (x1 dark theme, x0 light theme) and lay it over that
theme's paper (`_DARK_PAPER` grey / white), giving an opaque Grayscale8
pixmap -- the light result is pixel-identical to the old preview. A switch
swaps the pixmap in place on the existing item (no re-render; an
in-progress align rotation survives), recolours the backdrop, and flips
element name labels between near-black and near-white.

**Window title**: `"cloud2section"` unsaved, else `"cloud2section —
<name>.toml"` (filename only, no path/dirty marker).

## Undo/redo

Snapshot-based on `self._state` (deep copies). Every mutation funnels
through `_mark_dirty()`, restarting a 500ms settle timer; when it fires,
`_commit_undo_state()` pushes the previous state if changed (collapses an
edit burst into one undo step). Stack capped at 50; resets on open/new.

## Props panel formatting

`_PropsBase` gives every row a fixed-width left-aligned label; widest
label across all three props widgets sets the shared width
(`_finalize_labels_shared`, once). Spin boxes: 2dp except pixel size
(cell_size, 3dp). `QLocale` forced to `.` decimal separator. Override
spins have an inline "✕" clear button (→ blank = project default).

`_AutoStackedWidget` sizes to `currentWidget()`, not max-size-over-pages.

Per-section override fields "Slab depth"/"Depth layers"/"Pixel size" were
removed — legacy `slab_depth` migrates into `w_back`; `n_voxel_layers`
always project default (64); `cell_size` is project default for xray, CLI
auto-coarsens for surface.

Fields by type:
- **Facades**: Render mode only.
- **Sections**: Depth in front (`w_front`), Depth behind (`w_back`),
  Render mode, **Point size cut** (`cut_point_size`) — blank = default 1,
  explicit `0` disables the cut-line overlay entirely (`_OptSpinInt`
  treats 0 as real, distinct from blank).
- **All three**: "Include layout" checkbox (`include_layout`). Newly drawn
  elements start checked (schema default stays `False`).

Render mode combo lists only `xray`/`surface`, no blank row — always shows
the mode that will actually render.

**Grey default-value placeholder**: a blank unfocused override field shows
the effective default in grey via a swapped `QPalette`; clicking blanks it
for typing. Arrow keys on a blank field seed from the shown default.
`_OptSpinInt`'s blank sentinel is `minimum - 1` (not hardcoded 0), so
`minimum` itself stays a legitimate value — lets `cut_point_size` use
`minimum=0`. Step behavior: `3→2→1→0→0→…`, blank→0 on first down press.

**Clouds panel**: 2-column QTreeWidget (name · point count millions); see
"Clouds panel" below for the full tree/menu behavior.

**Cell size / transparent PNG / dark background PNG / create tiles for
PNG**: moved to Project settings > Settings tab (see @print-pages.md and
@xray-algorithm.md). Cell size combo (`CELL_SIZE_OPTIONS_MM = (2,3,4,5,7,10)`)
displays the **closest** preset but does **not** sync that value back to
`_pending` on refresh — the one exception among this dialog's fields, so
opening the dialog never silently coerces a legacy/hand-edited non-preset
value.

**"Too big for CAD -- enable tiles?" prompt** (`MainWindow._maybe_offer_tiling`):
while `tile_big_png` is off, after a successful foreground Process run and
before every macro/DXF/IFC export (not `images`, which copies raw PNGs),
the GUI checks the rendered images (`layout.images_needing_tiles` -- over a
CAD budget AND bigger than one 5 m tile, i.e. exactly the ones that would
otherwise get the lossy `_cadview` downsample, see @exports.md) and, if any,
explains the problem and asks whether to enable "Create tiles for PNG".
Yes sets it, saves the TOML (the export subprocess reads it from disk),
ticks the Settings checkbox if that dialog is open, and -- after a Process
run, whose macro was already written untiled -- re-exports the macro. No
is remembered per (project, image) for the session, so only a newly
oversized image asks again. Never asked from the silent background queue.

**Re-linking a missing cloud**: red row; right-click → Re-link… (see
"Clouds panel" below). `_ensure_clouds_present()` prompts before any
cloud read; aborts if declined or any remain missing.

**Portable cloud paths**: stored relative to the TOML folder
(`os.path.relpath`); falls back to absolute only with no TOML yet or no
relative path exists (different Windows drive). Save As re-relativises.

**Drag-and-drop**: a `.toml` anywhere on the window opens it (unsaved
prompt first); `.las`/`.laz`/`.e57` files add as point clouds (one preview
regen for the whole drop). A `.toml` in the same drop wins over cloud
files. `_CloudCanvas` opts out of drops (`setAcceptDrops(False)` on
view+viewport) — QGraphicsView accepts drops by default and its scene
swallows drag events otherwise.

**Window geometry** persisted via `QSettings`; 1400×860 on first run.

**Zoom: mouse wheel + trackpad pinch** (both canvases, `_CloudCanvas`).
The mouse wheel zooms around the cursor (1.15× per 120-unit notch,
proportional for high-resolution wheels). A trackpad pinch arrives as a Qt
native `ZoomNativeGesture` (Wayland pointer-gestures / X11 XInput 2.4),
caught in `viewportEvent` (and `event`, as a fallback) and zoomed by the
gesture's incremental scale delta. Mouse wheel vs. two-finger trackpad
scroll is decided by `_is_trackpad_scroll` — the event's scroll **phase**
ONLY (trackpads report Begin/Update/End/Momentum, a wheel `NoScrollPhase`).
Not by the device: on the user's Wayland laptop Qt reports every wheel
event, the external mouse's too, as the `TouchPad` device (v0.69.2, logged
with `CLOUD2SECTION_DEBUG_INPUT=1`), so the old "or a TouchPad device"
rule made the wheel pan and never zoom. Wheel zoom uses the delta as Qt
delivers it (natural-scrolling setting included, no `inverted()`
correction) -- the user's preferred direction, same as panoViewer (v0.69.3;
v0.69.2's physical-direction flip felt reversed). Also never by whether `pixelDelta` is present: a
high-resolution mouse wheel on Wayland can carry a `pixelDelta` too, and
the old "pixelDelta = trackpad" rule would make such a wheel pan instead
of zoom (defensive choice, v0.64.0).

**Zoom is clamped** (`_CloudCanvas._clamp_zoom_factor`, applied by
`_zoom_by` for both wheel and pinch) to `[fit_view()'s own scale × 0.15, × 40]` — relative to the
last `fit_view()` call, not an absolute number, since that's meaningless
across wildly different project sizes. Below the floor the whole building
would be squeezed toward the middle of the viewport with everything
effectively on top of everything else; above the ceiling you're only
looking at the render's own flat per-`cell_size` colour blocks, not new
detail (real user report on both ends). `_fit_scale` (the baseline) is
recaptured on every `fit_view()` call, i.e. every fresh preview load.

## Canvas items

**Zoom-invariant handles/arrows/labels**: `HandleItem`, `DirectionTriangle`,
and every canvas item's name-label `QGraphicsTextItem` set
`ItemIgnoresTransformations` — their on-screen size stays constant
regardless of the view's zoom (real report: at zoom-out on a large project
they shrank to unclickable/unreadable). Position still tracks the parent
normally; only the VIEW's own scale is ignored, which works cleanly here
because `FacadeItem`/`PlanBandItem`/`PlanRegionItem` never transform
themselves — they position children with already-scene-space coordinates
from `WorldTransform.world_to_scene`. The line/rectangle/band geometry
itself is deliberately NOT flagged — it represents real-world extent and
must keep scaling with zoom.

**`FacadeItem`** (TopViewCanvas):
- `sec_type="facade"`: line + direction triangle + P1/P2 handles.
- `sec_type="section"`: rectangle with fill + all 4 handles (P1, P2,
  front, back).
- Body drag translates P1+P2 together; direction triangle click reverses
  P1/P2 (flips n_hat).
- **`FacadeItem._uvn` = `u_hat × ẑ` = `(uy, -ux)` MUST match the outward
  camera side (+w) the CLI renders** (see @xray-algorithm.md's sign
  convention) — this has regressed once already (using the CCW normal for
  the rectangle mirrored the whole display vs. what actually renders); do
  not flip `n` again. The drawn triangle **icon** points at `-n` (into the
  cut/viewing direction) — a pure display rotation local to the drawing
  block only, no effect on geometry/handles.
- Default render_mode: surface for facades, xray for sections. New
  sections default `w_back=1.0` m so the back handle is reachable.

**Shift+snap** (draw mode): constrains a facade/section line to
horizontal/vertical (larger delta wins). **Shift+lock on resize**: holding
Shift while dragging an endpoint handle keeps the line's current angle
(only length changes) — different from drawing's 90° snap.

**Delete key**: deletes all selected sections with confirmation.

**`PlanBandItem`** (SideViewCanvas): horizontal band, top/bottom handles.
A plan's own band spans the full canvas width; a plan REGION's band
(`x_range`/`is_region` params, purple instead of green) is restricted to
its rectangle's world-X extent and read-only in X from this side — only
its top/bottom (Z) is editable here, matching its `PlanRegionItem`'s width
in the top view (see "Plan regions" below).

**`PlanRegionItem`** (TopViewCanvas): rectangle with 2 opposite-corner
handles, body drag, and one circular rotate handle (above the rectangle's
own top edge, visible only while selected) — no direction triangle, since
a region isn't tied to any line the way a facade/section is. `p1`/`p2` are
literally two of the rectangle's four true corners once rotated (see
geometry.py's rotated-rectangle helpers), so the existing free corner-drag
is already the correct "resize a rotated rectangle" gesture with no extra
logic; only painting, `boundingRect()` (which must also enclose the rotate
handle, or Qt clips it and it silently stops receiving clicks on a large
region), and the rotate handle's own position go through
`rotated_rect_corners`/`_aabb`/`_center_half_extents`. The rotate handle's
drag callback computes the new angle entirely in WORLD space
(`WorldTransform` Y-flips scene coordinates, so a scene-space angle would
silently have the wrong sign) — verified against three cardinal drag
directions. **Changing the angle alone must not resize the rectangle**:
`hw`/`hh` are derived from the p1/p2 diagonal decomposed AT the current
angle, so naively holding p1/p2 fixed while only changing `angle_deg`
shears it instead of rotating it (a square can collapse to a zero-height
sliver at 45°, a real bug caught before release) — both the rotate-handle
drag and the props panel's numeric angle field go through
`_resized_corners_for_angle`/`set_angle`, which rebuild p1/p2 to preserve
the CURRENT size at the new angle. Only shown while its OWNING plan is the
active tree selection (see "Plan regions" below).

## Clouds panel

QTreeWidget: one flat top-level leaf per project cloud (name + point-count
column). Scans are always pre-merged into a single .e57/.las before being
brought into a project (see CLAUDE.md's "Point cloud formats") — there is
no batch-import-as-one-named-unit feature; each `[[clouds]]` entry is its
own independent row, added via the "Add point cloud" button below the tree
(left-aligned; multi-select file dialog). Header IS shown (labels "Name"/
"Points") specifically so the divider is grabbable — column 0 (name) is
`QHeaderView.ResizeMode.Stretch` (fills whatever the side panel currently
leaves it, so it re-fills automatically on a splitter drag too), column 1
(point count, e.g. "897 Mio.", 8 chars max) is `Interactive`, starting at a
width sized to that from `QFontMetrics`, user-draggable from there.
`header().setStretchLastSection(False)` is required — Qt's default `True`
fights column 0's own Stretch for the last section's width regardless of
the two columns' explicit resize modes, which is what used to crop the
name roughly in the middle.

**Point counts are fetched by a background `_PointCountWorker`, never
synchronously on the GUI thread.** A cache miss shows "…" and queues the
path; the worker resolves a whole batch of pending paths off-thread, then
`_refresh_cloud_point_count_labels()` updates just the affected tree rows'
text **in place** (not a full `_rebuild_cloud_panel()`) so a background
resolve can never yank a selection out from under a user mid-action. The
worker writes a cache entry (possibly `None`, for a header read that
failed) for EVERY path it's given, so a failed path is never silently
re-queried forever. Cooperative-cancel on shutdown, same reasoning as
`CloudLoader` (see "Preview cache" below).

**Right-click ANY selection** (single cloud, or a Ctrl/Shift multi-select)
→ `QMenu`: **Re-link…**, **Remove**. Right-clicking outside the current
selection selects that row first (`_on_cloud_tree_context_menu`).
- **Remove**: one confirmation covering the whole selection.
- **Re-link…**: a lone cloud gets the original one-to-one file picker. A
  multi-selection asks for the new location of the FIRST one only; that
  file's parent folder is then applied to every other selected cloud by
  matching **its own existing filename** — one dialog re-points several
  relocated clouds at once. A cloud with no match in the new folder is
  left at its old path and reported in a summary warning, never silently
  dropped.

`_ensure_clouds_present`'s existing batch-confirm-then-relink flow (before
any cloud read) is unaffected by any of this — it drives `_relink_cloud`
directly, reused by the tree's single-cloud Re-link….

## Plan regions

A plan's regions (see CLAUDE.md's "Plan regions") are only materialised as
canvas items — one `PlanRegionItem` per region in the top view, one
narrower `PlanBandItem` per region in the side view — **while the OWNING
plan is the active tree selection** (`_show_plan_regions`/
`_hide_plan_regions`), regardless of which tab is currently focused; both
representations stay in sync so switching tabs always shows the current
selection. Avoids permanently cluttering the top view with rectangles
from plans nobody is editing.

**Selection is a parallel, NOT integrated, concept.** A region's tree/
canvas selection key is `(plan_index, region_index)`, tracked as
`self._selected_region` — deliberately separate from the generic
`_selected_key` (`(sec_type, index)`) used for facade/section/plan, which
stays pointed at the OWNING PLAN even while a region is selected (so
"Process selected" etc. still target the plan, since a region has no
render job of its own). This was a deliberate scope decision: integrating
regions into `_selected_key` would have meant teaching ~12 existing call
sites (`items = self._state.get(sec_type + "s", [])`-shaped code) a
tuple-shaped index; keeping it parallel meant only `_select_item` itself
needed a small hook (show/hide regions on plan select) instead of a
wider retrofit.

Selecting a region switches the props stack to a small
`PlanRegionPropsWidget` (Name/Floor Z/Ceiling Z/Angle only — render mode/
clouds/point size are inherited from the parent plan, no fields for them)
and highlights that region's own canvas items, leaving the plan's own
band unselected. The Angle field is a numeric alternative to the canvas's
rotate handle for an exact value a drag can't easily hit; editing either
one updates the other and the side-view band's `x_range` (which changes
with rotation — see `PlanRegionItem`'s note above).

**"+ Region" button** (next to "+ Plan", enabled only when a plan or
region is selected) calls `_start_draw("region")` — same dispatch as
facade/section drawing, which already switches to the top view for any
mode other than `"plan"`, so no special-casing was needed there. Drawing
emits `region_draw_requested(p1, p2)`; the new region defaults to the
parent plan's own Z range (a visual no-op until its side-view handles are
dragged to diverge).

**Region tree rows have `ItemIsDragEnabled` stripped** — `_SectionTree`'s
drop handler assumes an int index; a region's index is a `(plan, region)`
tuple, and reorder arithmetic on it would raise `TypeError`. Reordering
regions within a plan isn't supported; the fix is "never start a drag
from a region row," not "teach the reorder code tuple indices."

## Right-mouse pan / Shift+left pan / two-finger trackpad pan

**v0.69.1** (real report "cannot move with the mouse"): middle-drag pans
too, and so does a PLAIN left-drag that starts on empty canvas or the
background image -- the press still reaches the scene (a click on empty
space keeps deselecting), the pan only starts once the mouse has moved
`QApplication.startDragDistance()`. An item under the cursor keeps its own
left-drag. `CLOUD2SECTION_DEBUG_INPUT=1` prints every wheel event's phase /
device / deltas and how it was classified (mouse wheel vs trackpad) to
stderr -- for diagnosing a wheel that doesn't zoom on some setup.

`_CloudCanvas` manually tracks pan state, adjusts scroll bars directly on
right-press/move/release — does NOT use Qt's `ScrollHandDrag` (left-button
only). Right-click is otherwise unused in the canvas (no context menu), so
this is a clean rebind, not a conflict — pan used to be middle-mouse, moved
to right-click on real user request (most trackpads have no reliable
middle-click). **Shift+left-click also pans**, gated to when the click
lands on empty canvas or the background image (`itemAt(pos) in (None,
self._bg_item)`) and `not self._draw_mode` — an interactive item under the
cursor keeps Shift for its own meaning (draw axis-snap, handle angle-lock).
Shares `_pan_last` state; release triggers on either RightButton or
LeftButton while `_pan_last is not None`.

A plain two-finger trackpad scroll also pans directly (see
`_is_trackpad_scroll` above for how it's told apart from a mouse wheel);
pinch zooms, and Ctrl+two-finger-scroll still zooms too (both subject to
the zoom clamp above), for a trackpad/compositor without pinch support.
The mouse wheel always zooms.

## Progress indicator — non-modal, one shared pair

There is no modal progress dialog anywhere in the app (the old
`ProgressDialog`, previously shown for CLI generation, was removed — real
user request: rendering is a background system, so its progress must never
lock the window the way that modal did). Every background activity except
cloud-preview loading (which has its own dedicated pair, see "Preview
loading" below) shares one status-bar pair: `_activity_progress_bar` +
`_activity_cancel_btn`, permanent widgets next to the loading pair, hidden
until something is running.

- **Foreground generate** (`_run_generate`, "Process all/selected"): shown
  indeterminate on start, hidden in `_on_proc_done`/`_on_proc_error`/
  `_cancel_generate`.
- **Background render queue** (`_bg_maybe_start`): shown indeterminate when
  a batch actually spawns, hidden by `_bg_cancel` itself whenever it kills a
  running batch (so every one of its many call sites — cloud list changes,
  project rename, etc. — gets this for free) and by `_bg_on_done`/
  `_bg_on_error` when a batch finishes with nothing left dirty.
- **Export** (`_run_export`): shown indeterminate on start (export is a
  pure `sections.json` transform, never streams progress), hidden in
  `_on_export_done`/`_on_export_error`/the new `_cancel_export`.
- **Real percentage when available**: a streaming render's job echoes
  `NAME: streaming NN%` lines (`cli._stream_progress_echo`) — the module
  helper `_last_stream_percent(raw)` (shared by `_on_proc_output` and
  `_bg_on_output`) extracts the last such line's percentage from a chunk of
  subprocess output and switches the bar from indeterminate to determinate.
  A non-streaming job never emits these lines, so the bar just stays a
  generic "busy" indicator for it — same as before, just non-modal now.
- **Cancel** (`_activity_cancel_btn` → `_on_activity_cancel_clicked`): a
  single click target dispatches to whichever of the three is actually
  running (foreground generate takes priority, matching `_run_generate`'s
  own "foreground wins" rule elsewhere) behind the same confirm-then-cancel
  `QMessageBox.question` pattern the loading pair's
  `_on_load_cancel_clicked` already uses.

Kept as a *second* pair rather than folding cloud-preview loading in too:
the loading pair's cancel path (`requestInterruption()` on a QThread) is a
different, already-correct mechanism from killing a QProcess, not worth the
added risk of touching it for polymorphism. All four activities
(loading/queue/export/foreground generate) are mutually exclusive at any
given time (existing guards in `_bg_maybe_start`/`_run_generate`/
`_start_cloud_load`), so only one pair is ever visible. v0.69.1:
`_start_cloud_load` itself now stops (and requeues) a background batch
that is still running -- before, cancelling a load let the queue start a
batch, and entering Align then started a new load next to it: two bars,
two Cancel buttons (real report). That batch was rendering the old
orientation anyway; the queue restarts when the load ends.

## Log window (`LogWindow`, Ctrl+L)

A `QTextEdit`-backed, non-modal `QDialog` — every subprocess's merged
stdout/stderr streams into it live (`_on_proc_output`/`_bg_on_output`/
`_on_export_output`, each just `self._log_win.append(raw)` on its chunk, no
timestamp — a raw chunk is arbitrary and possibly mid-line, so stamping
every one would be noise). The three activities' own start/finish/cancel
lines are the ones worth timing, so those go through two dedicated
`LogWindow` methods instead of a plain `append`:

- `milestone_start(key, text)` — appends `[HH:MM:SS] text`, remembers the
  moment under `key` (one of `"generate"`/`"background"`/`"export"`, one
  per activity in the "Progress indicator" section above).
- `milestone_end(key, text)` — appends `[HH:MM:SS] text (Ns)` /
  `(Nm NNs)` / `(Nh NNm)` (`_fmt_elapsed`), the elapsed time since the
  matching `milestone_start` for that same `key` (silently omitted if the
  key was never started — a log cosmetic, not worth guarding harder).
  Elapsed time is measured off `time.monotonic()`, kept alongside the
  wall-clock stamp used for display, specifically so a run straddling a
  DST change never reports a jumped/negative duration.

`append` (v0.54.0) inserts through a `QTextCursor` bound to
`self._text.document()`, never the widget's own `self._text.textCursor()`.
The widget stays read-only for typing, but a click still repositions its
own cursor for selection/copy — a normal thing to do while reading a
live-updating log — and `QTextEdit.insertPlainText`/a cursor's `insertText`
land AT THAT CURSOR, not necessarily the document end. Inserting via the
widget's own cursor used to mean every append after such a click landed at
the click point instead of the end, splicing new output into the middle of
old — which read exactly like a graphical glitch ("old lines stuck at the
bottom that won't go away") when the content had actually just gone out of
order. Autoscroll is likewise NOT `ensureCursorVisible()` called
unconditionally (same problem — it follows the widget's own cursor): it's
decided from the vertical scrollbar's position *before* the insert (only
follow if the view was already pinned to the bottom — a user scrolled up
to read earlier output shouldn't get yanked back down on every incoming
chunk), and when following, done via `ensureCursorVisible()` on a temporary
end-cursor with the widget's real cursor/selection saved and restored
around the call (no repaint happens in between, so a user's active
selection is never visibly disturbed even while chunks keep arriving).
Do **not** "simplify" this to `scrollbar.setValue(scrollbar.maximum())`
read right after the insert — verified empirically that `maximum()` is
stale immediately after `insertText()` (`QAbstractScrollArea`'s range
recalculation is deferred, not synchronous), so pinning to it undershoots
by one append every time and drifts arbitrarily far from the true bottom
over many rapid appends.

## Foreground generate no longer freezes editing

`_set_generating(True/False)` now only disables starting ANOTHER
render/export (`_gen_all_act`/`_gen_sel_act`/`_regen_act`/export actions) —
it no longer disables `_tabs`/`_props_stack`/`_tree`/the add-facade/plan
buttons. The canvas, parameters panel, and tree stay fully live during a
foreground "Process all/selected" run, exactly like they already do during
the background auto-render queue (which never called `_set_generating` at
all). This is safe, not just cosmetic: `_on_proc_done`'s
`_run_launch_dirty` reconciliation already exists specifically to handle
"a name edited again while this run was still in flight" correctly — it
was just effectively unreachable before, since the frozen UI prevented
triggering that edit in the first place.

## Generate mechanism

`_run_generate()` spawns the CLI via `QProcess`, program + arguments from
`gui_common._cli_command` (v0.69.0): the Rust `c2s` for `run` and `export
macro|dxf|images` when found (next to `sys.executable` -- `/app/bin` in the
Flatpak --, on PATH, or the dev build `rust-cli/target/release/c2s`), else
`sys.executable -m cloud2section ...`; IFC always Python;
`CLOUD2SECTION_NO_RUST_CLI=1` forces Python. Both CLIs print the same
`▸ rendering` / `NAME: streaming NN%` lines the queue parses, both call
`setsid()` under `CLOUD2SECTION_GUI_SUBPROCESS` (Cancel's killpg), and
`_spawn_env` points `C2S_RESOURCES` at this package's resources folder so
`c2s` macros reference the same template paths. **Do not** guess the
Python console-script path from `sys.executable.parent` — wrong under
Flatpak. `errorOccurred` is
connected so a `FailedToStart` launch failure can't silently leave the
status-bar activity pair stuck visible forever.

## Preview cache (top/side X-ray)

Cached in the sections folder (`preview_top.png`, `preview_side.png`,
`preview_meta.json` with the ordered cloud-path list + bounds), so
reopening a project never re-reads multi-GB clouds. Keyed to the ordered
cloud-path list, compared as resolved files (not raw strings) — so the
same project opened from a different sync root, or after
absolute→relative path migration, still hits the cache.

The cached PNGs are the white-ink `LA` form (see "Light/dark appearance");
a cache written before that (opaque dark-on-white `L`) still loads.

Flows: adding the first cloud renders+caches the merged preview; Open
Project loads the cached preview with no cloud read ("no preview — click
Regenerate" if missing); Regenerate preview button re-reads on demand.

**Preview loading is non-modal** — never calls `_set_generating`, so
drawing/editing/the tree (including Project settings…) stay usable during
a multi-GB cloud read. Guards against a second overlapping load.

**Preview-load progress shows ONLY in the status bar, not a popup dialog.**
`_load_progress_bar`/`_load_cancel_btn` are permanent status-bar widgets,
shown by `_start_cloud_load`, hidden by every completion path.
`_on_load_progress` sets ONLY the stage description as the status message
(`self._status.showMessage(msg)`) — the percentage is NOT also appended to
that text, since the progress bar itself already shows it (Qt's default
"%p%" overlay); duplicating it in both places was a real reported
complaint. `_load_cancel_btn` reuses the confirm-then-cancel UX
(`_on_load_cancel_clicked` → `QMessageBox.question` → `_cancel_load`). This
is its own dedicated pair, separate from `_activity_progress_bar`/
`_activity_cancel_btn` (see "Progress indicator" above) — the other three
background activities' shared pair is never touched anywhere in the
cloud-loading flow. A third permanent group, `_align_angle_field` +
`_align_reset_btn`/`_align_apply_btn`, appears only while "Align to
Building Axes" is active (see CLAUDE.md/print-pages.md's Georeference
section) — plain widgets, not a progress indicator. `_align_angle_field`
is a `QDoubleSpinBox` mirroring the align handle's angle live in both
directions: dragging the handle updates the field
(`_on_align_handle_moved`, signals blocked while writing it back so this
can't recurse into the field's own handler), and typing an exact value
into the field moves the handle and live-rotates the preview the same way
a drag would (`_on_align_angle_field_changed` → `set_align_handle_angle`
+ `_on_align_handle_moved`) — `AlignHandleItem.set_angle` (the method
`set_align_handle_angle` calls) is a silent, non-drag repositioning with
no `on_move` callback of its own, so the field's handler drives the
preview rotation itself rather than relying on that call to do it.

**`CloudLoader` streams per-file, never resident-loads the whole project**
— reads each file only ONCE per pass (2 reads/file for both views
combined, via `render_top_and_side_streaming`, not 4). Two-pass shape: a
bounds pass (exact running min/max of depth axis + capped evenly-strided
reservoir sample of in-plane axes) and an accumulation pass (chunked
voxel-id-encode + `np.unique` dedup per file, merged periodically) —
never holds more than one file's points resident. Dedup on voxel ids
(bounded by grid size, not point count) — exact, not a per-file
approximation. Verified bit-identical against the whole-array
`render_top_view`/`render_side_view` when no file needs subsampling
(`tests/test_projection.py`).

Per-*file* bounding is a no-op when the whole project IS one huge file: a
pre-merged/"unified" E57 export (Cyclone Register 360 can write one
combined scan for a whole project) can be a single `scan_count == 1` file
with hundreds of millions of points — pye57's own `read_scan` allocates one
buffer sized to the WHOLE scan, which OOM-killed the process on a real
944M-point, 28 GB single-scan file just opening the preview. Before calling
`CloudLoader`, `cli._stream_units` expands any E57 scan larger than
`_STREAM_E57_CHUNK_PTS` into several `("e57chunk", path, scan_index,
n_chunks)` units instead of one `("whole", path)` unit — `n_files` in
`render_top_and_side_streaming` becomes the chunk count, so the existing
reservoir-cap and progress-callback math (already divided by `n_files`)
naturally stays bounded/fine-grained with no changes to projection.py.
This same unit/reader machinery (renamed from preview-only names — it's no
longer preview-only, see @known-issues.md's "Aggregate render-time memory")
is reused by `cli.run()`'s full-resolution streaming render.
`cli.CloudUnitReader` delivers the chunks (via its `load_xyz` method, the
shared `load_fn` both the preview and the full-resolution streaming render
pass in): this libE57Format build's
`CompressedVectorReader.seek()` raises `ErrorNotImplemented`, so a chunk
can't be re-read by position on demand — the reader instead keeps one
open forward-only reader per (path, scan_index), handing out the next
chunk each call and reopening from the scan's start once `n_chunks` have
been delivered (which happens naturally: the two-pass loop visits every
unit, in the same order, exactly twice).

**Cancelling a load is cooperative, NEVER `QThread.terminate()`.** The
loader checks `isInterruptionRequested()` once per file (piggybacked on
the existing per-file progress callback), so it stops on its own within
roughly one file's read+process time; `_cancel_load()` requests
interruption and detaches immediately without blocking. **Do not go back
to `terminate()+wait()`** — forcibly killing a thread mid numpy/pye57 C
call is unsafe: the interpreter can lose track of a lock (the GIL itself,
or a heap allocator lock) that thread happened to be holding, hanging the
whole process forever, not just this thread, until force-quit; a harsher
case can instead corrupt interpreter state and crash later on an unrelated
repaint. This was a real reported bug ("interrupting an in-flight 350-scan
load freezes the app and it never recovers"), traced to exactly this
pattern. Every `ready`/`error`/`progress` signal handler checks the
emitting loader is still `self._loader` (identity, not just existence) —
a detached/cancelled loader can still emit one more signal before its next
checkpoint actually stops it, and a stale signal must never stomp state a
newer load already established. Shutdown (`_bg_shutdown`, project close/
open/new/app quit) additionally does a short *bounded* `wait(2000)` after
requesting interruption — unlike the interactive-cancel path, something
real (the window) is about to be torn down underneath a still-running
QThread there, which is its own crash risk independent of the above.

**Known trade-off, accepted**: every file is read TWICE regardless of
project size (once per pass) — slower first preview for a typical small
project, to fix an OOM/wall-clock problem that only bites at ~300 files.
Grid-bounds outlier trimming is reservoir-sampled, not exact. Both
accepted since this is only ever the interactive preview, never the final
exported render (which still goes through the single-pass
`generate_xray`/`_load_all_clouds` path — see @concurrency-memory.md for
that path's own aggregate-memory ceiling). Future lever if the small-
project slowdown matters: `_cloud_point_count` already sums file headers
for free, could route a small project back to the old resident loader —
not implemented (product tradeoff, not silently decided).

## Draw-preview lifetime (crash fix)

The interactive draw preview reuses a single persistent `QGraphicsItem`
updated via `setLine()`/`setRect()` per mouse-move, instead of remove+add
churn (the old churn freed items still referenced by a pending
`paintEvent`, causing a use-after-free segfault on a large/slow scene).
`mouseReleaseEvent` tears the preview down *before* emitting the
`*_draw_requested` signal.

**Preview pixmap hardening (`canvas.pil_to_pixmap`)**: two defensive fixes
from a crash report on a large-cloud project, neither fully confirmed
as root cause (Qt/PyQt6 ship no debug symbols for the crashing frames) but
both cheap and well-justified regardless:
- `QImage(data, w, h, stride, fmt)` is immediately `.copy()`'d — the
  standard defensive pattern for this constructor (Qt's own documented
  caveat: the raw buffer must outlive the QImage *and any undetached copy
  derived from it*); `QPixmap.fromImage()` right after should already force
  an owning conversion, but forcing the copy explicitly removes the whole
  class of risk for near-zero cost.
- The pixmap actually uploaded to the compositor is capped at
  `_MAX_PREVIEW_PX = 8000` px on its longest side (LANCZOS-downsampled if
  the source preview image exceeds it), matching the same class of
  GPU-texture ceiling this project already guards against for FreeCAD/QCAD
  (see @exports.md's CAD tiling budgets) — the live preview canvas had no
  equivalent guard before. The background `QGraphicsPixmapItem` is then
  `setScale()`'d back up to fill the ORIGINAL pixel footprint, so every
  world↔scene coordinate mapping built from the un-downsampled size is
  completely unaffected — only the actual texture fed to Qt shrinks.

## Background render queue

A few seconds after a facade/section/plan is drawn/edited, its PNG
re-renders in the background so images stay (mostly) ready at export time.

- **Enqueue**: every section-level change site calls `_bg_enqueue(name)` —
  draw/edit, canvas geometry/plan changes, props changes, direction
  reversal, rename (old name discarded); delete only discards. Identity =
  the unique item `name`. `_mark_dirty` itself is NOT hooked (also fires
  for cloud/project edits and undo restores) — undo/redo is an accepted
  gap; export staleness check still catches missing names.
- **Rename is metadata-only when possible** — `_rename_item` tries
  `_try_rename_metadata_only` first (renames the PNG on disk, patches
  `name`/`filepath` in sections.json + the sticky layout column key — see
  @exports.md); falls back to discard+enqueue re-render otherwise.
- **On-load staleness check**: `_load_file` enqueues every name in
  `_stale_export_names()`. Compares geometry too (`_geometry_matches`) at
  **1e-4 m (0.1mm) tolerance, deliberately not tighter** — renders read
  geometry from the TOML (4-decimal precision), while a fresh in-memory
  canvas element keeps full float precision (up to 5e-5 apart); a tighter
  tolerance made every freshly-drawn element permanently "stale."
- **Debounce + batch**: `_bg_timer` (single-shot, 3000ms) fires
  `_bg_maybe_start`, batching all dirty names into one `run <shadow>
  --no-macro --only n1 --only n2 …` QProcess. Status bar shows the batch,
  then a per-job marker parsed from the CLI's flushed `▸ rendering <name>
  …` output.
- **Shadow TOML**: `.{stem}.autogen.toml` next to the real TOML (same
  folder → relative paths resolve identically); user's file only written
  on explicit save. `--no-macro` skips macro generation. Deleted on
  shutdown, gitignored.
- **Guards** (skip silently, dirty survives): unsaved project, CloudLoader
  running, foreground run/export/batch in progress, no clouds/missing
  cloud files, no valid names. **Transient guards self-heal**: skipping on
  a still-running loader/foreground/export/batch re-arms `_bg_timer`, and
  every completion handler also kicks `_bg_maybe_start` directly.
  Persistent guards (no TOML/no clouds) don't re-arm; retry on next
  enqueue/save.
- **Failure**: nonzero exit or FailedToStart moves inflight names to
  `_bg_failed` (status bar points at the Log; no auto-retry) until edited
  again.
- **Coexistence**: UI stays live during background rendering. Foreground
  Process run cancels+requeues the background batch first;
  `_on_proc_done` clears dirty/failed for names the run covered, resumes
  the queue. **`_run_launch_dirty` snapshot**: `_run_generate` snapshots
  `self._run_launch_dirty = set(self._bg_dirty)` right after save;
  `_on_proc_done` intersects that snapshot with the run's covered names
  before clearing — a mid-run edit to a name outside the snapshot stays
  dirty (fixes a real bug: a point-size change during "Process all" not
  triggering a re-render).
- **Outdated PNGs are deleted, not orphaned**: `cli._cleanup_replaced_pngs`
  (every `run`, before the new sections.json is written) deletes files
  the previous sections.json referenced but the new list doesn't, plus
  tile sidecars. `gui._drop_render_metadata` removes entry+PNG+sidecars
  immediately on element delete/rename-fallback (skips mid-batch/run — CLI
  cleanup catches those after). Metadata-only rename/renumber paths delete
  old-stem CAD sidecars after renaming the base PNG. Files never
  referenced by any sections.json (pre-existing leftovers) are untouched.
- **Foreground Process also skips the macro** (`--no-macro`, same as
  background) — the `.FCMacro` is only (re)written by explicit Export →
  Export FreeCAD Macro or bare CLI `run` without `--no-macro`.
- **Quit confirmation while rendering**: `closeEvent` asks before the
  usual unsaved-changes prompt whenever a foreground/background subprocess
  is running. On Yes it cancels the foreground run and export
  too (`_cancel_generate`/`_cancel_export`, whole process group), not just
  the background queue -- leaving them to QProcess's destructor killed only
  the direct child and orphaned `--jobs 0`'s workers.
  `_kill_process_tree` ends with `waitForFinished(2000)`, so a caller that
  drops its QProcess right after (`_bg_cancel`) never destroys a
  still-running one ("QProcess: Destroyed while process is still running").
- **Terminal noise**: `main()` defaults `QT_LOGGING_RULES` to
  `qt.qpa.wayland.textinput=false` -- Qt's Wayland text-input plugin logs a
  harmless "Trying to disable … but … is focused" on nearly every focus
  change.
- **Cancel kills the whole process GROUP**, not just the direct child.
  `--jobs 0` forks a `ProcessPoolExecutor` of real OS children of the
  spawned CLI process (not of the GUI); a plain `QProcess.kill()` only
  SIGKILLs the direct child (a QProcess-spawned child shares the GUI's own
  process group by default, so `os.killpg()` on it would kill the GUI
  too) — an already-forked worker was simply orphaned and kept rendering
  after Cancel. Fix: `gui._spawn_env()` sets
  `CLOUD2SECTION_GUI_SUBPROCESS=1` on every GUI-spawned subprocess;
  `__main__.py` calls `os.setsid()` when that var is set, making the
  process (and its later forks) leader of a new process group;
  `gui._kill_process_tree(proc)` then `os.killpg(pid, SIGKILL)`s the whole
  group. A plain terminal `python -m cloud2section run` never sets the
  var, so interactive Ctrl+C is unaffected.

## Reordering elements

Sections tree supports drag-drop reorder **within a category**
(cross-category drops rejected). A drop moves the state list, rebuilds
canvas+tree, marks dirty; re-running `run` emits sections.json/macro in
the new order. **Caveat**: the macro is idempotent by object name, so
re-running does NOT reorder objects already in an open FreeCAD document —
new order only appears in a fresh document.

## Multi-select and right-panel polish

`_SectionTree` selection mode is `ExtendedSelection` (Ctrl/Shift-click
across categories; drag-drop reorder still refuses cross-category moves).

**Parameters editable only for exactly one selected item** — structural:
0 or 2+ selected switches props panel to a placeholder page rather than
disabling fields. `_on_tree_selection_changed` reads via
`itemSelectionChanged`, not `currentItemChanged` (wrong target while
ctrl-click-extending).

`_delete_selected_items` deletes every tree-selected item across
categories, applying deletions within one category in descending index
order (captured once before any pops).

No in-panel "Generate" button — background queue + on-load staleness
check converge automatically; manual generation is Process menu
(Ctrl+R / Ctrl+Shift+R).

## File dialogs

`main()` sets `QT_QPA_PLATFORMTHEME=xdgdesktopportal` before
`QApplication` so file dialogs use the modern GNOME (GTK4) chooser. Save
dialogs auto-append `.toml`. Last-used folder remembered via `QSettings`.


## Duplicate element names

Facades, sections and plans share ONE namespace — PNG filenames,
`sections.json` entries and FreeCAD object names (`layout._ident`, which
keeps only alphanumerics, so "EG 1" and "EG_1" collide too) — so two
elements with the same name means only one is ever rendered/imported.
`project.name_key`/`duplicate_names` define the collision; the GUI
(`MainWindow._name_conflicts`) checks it across all three kinds:

- **Props-panel Name field**: an inline red warning under Name updates
  live; a one-off `QMessageBox` warning pops when the edit is committed
  (Enter / focus-out, de-duplicated per name). While the name collides,
  `_on_props_changed` does NOT enqueue a background render (it would
  overwrite the other element's PNG) and a rename away from a still-shared
  name doesn't discard that name's queue entry.
- **Tree double-click Rename dialog**: a duplicate is refused with a
  warning (the element keeps its old name).
- **CLI**: `cloud2section run` prints a `[WARNING] Duplicate element name`
  line per colliding group (hand-edited TOMLs).

### Same name on different buildings

Two buildings can each have e.g. a "North" facade. The collision above is
checked on each element's **identity**, not its bare name
(`project.qualified_names`, shared by `load_project` and the GUI's
`MainWindow._render_ids`/`_rid`): a name used once is its own identity;
when a name repeats, every element of that group with a Building set
becomes `"<building> <name>"`. That identity is what the render queue,
`--only`, sections.json, PNG filenames, drawing-number tables and FreeCAD
object keys/Level labels use; the bare name stays in the TOML/canvas
and on the print page; the Sections tree shows EVERY element with a
Building as "<building> <name>" ("House Northfassade"), shared name or
not (`_tree_text`, display only) (`SectionDef.title` → `PlanName`). Only a group that
still collides afterwards (same building, or several with none) warns.

Identities are *derived*, so an edit to one element can change another's:
naming the barn's facade "North" turns the house's existing "North" into
"house North" (and deleting it turns that back). Every name/building edit
and delete therefore snapshots identities first (`_ids_snapshot`) and
calls `_reconcile_ids` after, which renames the affected cached PNG +
sections.json entry in place (`_try_rename_metadata_only`), falling back
to drop + re-render. Consequence in FreeCAD: an identity change is a
rename there too — the old "North" Level stays behind as an orphan (see
known-issues.md), so set names/buildings up before tracing.

## Per-element Building field

Facade/section/plan props carry a **Building:** row above Name (TOML:
`building`, written only when non-empty). It is print-page
annotation — it feeds the title block's `BuildingName` field (see
print-pages.md) — plus, only for an element whose name is shared with
another, part of its identity (see "Same name on different buildings");
editing it never enqueues a re-render unless that identity rename can't
be done metadata-only
(the field has its own `building_changed` signal → `MainWindow._on_building_changed`, separate from `changed`).
