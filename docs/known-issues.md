# Known issues / future work

- **Georeference origin/rotation change doesn't re-map existing picks**:
  changing `origin_e`/`origin_n`/`origin_elevation` (Site tab) or re-running
  "Align to Building Axes…" after facades/sections/plans already exist is
  **warn-only** — the local frame those points are expressed in changed, but
  the stored points themselves don't move; the GUI flags this and the user
  re-picks by hand (deliberate scope decision, see CLAUDE.md's Georeference
  section — the old→new frame composition is a knowable rigid transform, so
  an "auto re-map existing picks" mode is possible as a follow-up, just not
  built). `_cloud_bbox`'s E57 path also has a narrower gap: a header that
  doesn't declare the optional `cartesianBounds` element falls back to
  sampling only the FIRST streamed chunk of each scan for the
  georeferenced/not-georeferenced bbox check — fine for the LV95-vs-local
  (millions-of-metres) distinction this decides, but not a precise bbox.
- **FreeCAD cursor offset**: resolved by design — all images are flat on
  the XY plane, the top working plane is always active. No per-section
  proxy, no cursor offset issue.
- **Renaming/removing a facade/section/plan orphans its old Level**: every
  per-element object is keyed off `_ident(el.name)` (see `freecad_macro.py`),
  so a rename (or deleting the element from the project) makes the macro
  create a fresh Level/Datum/etc. under the NEW key next run, leaving the
  OLD key's Level (a BuildingPart) behind in the tree — reported as "Datum
  elements getting multiplied" across repeated re-imports as element names
  were tweaked over time. The Datum compound itself is now pruned
  automatically (`freecad_macro._prune_stale_datums`, incl. a Name-based
  fallback for Datums created by a pre-fix macro version, which never got a
  C2SKey) since it's pure cloud2section-owned reference geometry. The Level
  is deliberately left alone — it may hold the user's own traced Draft/BIM
  work filed inside it — so a renamed/removed element still leaves an
  orphaned, empty-looking Level (plus, for a removed SECTION, its own
  tick/letter marks on any plan that printed it) for the user to notice and
  delete by hand. Unchecking a section's "Include layout" (keeping the
  element itself) IS fully handled: its marks are actively removed from
  every plan's "To print" content, not just skipped going forward.
- `--only` re-loads the full cloud **when that job doesn't stream** (see
  the streaming-render entry below — a streaming-eligible `--only` job now
  reads its cloud in bounded chunks instead); a bounding-box pre-filter
  would still speed up the non-streaming case for large clouds with many
  spatially separated sections (it does merge into the existing
  `sections.json`, so untouched images keep their placement — only the
  cloud read is unoptimised there).
- Intensity channel not yet used as an alternative X-ray accumulation
  source.
- `flip_y` option not implemented (may be needed for some FreeCAD
  versions).
- North orientation and Z0 Level altitude labelling: implemented (see
  docs/print-pages.md's Georeference / Origin-altitude-annotations sections).
  Still open: per-element absolute-height annotation on individual
  sections/facades (only the shared Z0 Level line and each plan's origin
  text carry it today).
- Aggregate render-time memory: **solved for xray- and surface-mode
  facades/sections/plans/plan-regions on E57 clouds**
  (`projection.generate_xray_streaming`/`generate_surface_streaming`, wired
  into `cli.run()`'s per-job decision — see docs/concurrency-memory.md's
  "Streaming render" section). A job whose clouds would exceed available
  RAM streams them directly from disk in bounded chunks instead of going
  through the shared resident array `cli._load_all_clouds` builds for
  everything else, so neither a full ~300-station scan-group project nor a
  single pre-merged/"unified" E57 export (one scan, hundreds of millions of
  points — a real 944M-point, 28 GB single-scan file used to OOM the whole
  process) needs to be fully resident to render.
  Corrected claim from this entry's earlier wording: surface mode's
  per-pixel depth-buffer merge is NOT a materially different algorithm from
  xray's voxel merge — `generate_surface` already does the needed
  cross-chunk-shaped primitive for its per-cloud `point_size_overrides`
  path (rasterize independently, then `take = depth_i > pix_depth`), just
  across clouds instead of chunks. The real, narrower constraint is that
  `_dilate_points` needs every point within `point_size` pixels present in
  one call, so a streaming chunk can never be dilated on its own before
  merging (would seam at chunk boundaries) — `generate_surface_streaming`
  accumulates a RAW, undilated depth/rgb buffer across every chunk and
  dilates exactly once, at the end. See its docstring for the invariant.
  A known, accepted gap in the surface path: `_load_e57`'s data-level
  "all-zero colour → scanner had no camera, drop colour" fallback isn't
  replicated streaming-side — only a cheap header-level check
  (`cli._e57_has_rgb`, does the schema declare `colorRed` at all) decides
  the "no RGB, fall back to xray" branch, so a colour-schema-but-all-zero-
  data E57 (rare) would render a black surface instead of falling back.
  Still open, deliberately out of scope for this fix:
    - **LAS/LAZ clouds** — `cli._load_las` still reads the whole file in
      one `laspy` call; there is no chunked LAS/LAZ reader yet (laspy does
      expose a native `chunk_iterator()` API — adding one, on the same
      `cli._stream_units`/`CloudUnitReader` "unit" abstraction the E57 path
      uses, is a smaller, separate follow-up).
    - A job that can't stream (any LAS/LAZ cloud) and still looks too big
      for RAM gets only a residual warning, same as before this fix --
      `cli.run()` still loads and renders it the old way. Non-streaming
      surface-mode jobs also keep their existing, separate mitigation (10
      GB/worker budgeting for `--jobs 0`, see docs/concurrency-memory.md) —
      unrelated to and unchanged by this fix.
  The GUI's own top/side preview (`gui.CloudLoader` / `cli._stream_units` /
  `cli.CloudUnitReader`) already streamed a single huge scan the same way
  it streams a scan-group's many files, in bounded chunks, before this fix
  — that machinery (renamed from its preview-only names since it's now
  shared) is what the full-resolution render paths above reuse.
- Plan regions (see CLAUDE.md's "Plan regions") only apply in xray mode —
  a surface-mode plan with regions renders with just the plan's global
  range plus a `[WARNING]`; extending `generate_surface`'s depth-buffer
  algorithm for regions is a separate, unattempted effort.
- Point-cloud cleaning was built, evaluated on real reflection/through-
  glass data, and removed (v0.41.0) — see git history around that version
  if this ever needs revisiting; per-point local signals (density/normal/
  color) can't distinguish this artifact class from real data, only a
  global intensity comparison showed any real separation, at a real
  precision/recall cost the project didn't want to accept.
- Python's ~600 unit tests went with Python (v0.71.0, tag `last-python`).
  What they proved for the ported code is kept by the 903 recorded cases and
  the engine cases (docs/rust-migration.md). Not kept one for one: the Qt
  GUI's own tests (the Rust app has its window tests; docs/gui-behavior.md
  still to re-check), and single-rule checks that used stand-in projects
  (macro numbering and letter tags, georeference detection thresholds, RAM
  budget, tile sidecar reuse). Port such a rule as a Rust test when that
  code is next changed.
- **`e57` crate held at 0.11.14**: 0.11.15 changes the bytes of the synthetic
  E57 files the `_write-e57` test hook writes (10 golden cases; reading is
  unaffected). Update it only together with a reviewed `C2S_BLESS=1` re-record.
