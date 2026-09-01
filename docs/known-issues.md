# Known issues / future work

- **FreeCAD cursor offset**: resolved by design — all images are flat on
  the XY plane, the top working plane is always active. No per-section
  proxy, no cursor offset issue.
- `--only` re-loads the full cloud; a bounding-box pre-filter would speed
  this up for large clouds with many spatially separated sections (it does
  merge into the existing `sections.json`, so untouched images keep their
  placement — only the cloud read is unoptimised).
- Intensity channel not yet used as an alternative X-ray accumulation
  source.
- `flip_y` option not implemented (may be needed for some FreeCAD
  versions).
- North orientation and Z0 Level altitude labelling: implemented (see
  @print-pages.md's Georeference / Origin-altitude-annotations sections).
  Still open: per-element absolute-height annotation on individual
  sections/facades (only the shared Z0 Level line and each plan's origin
  text carry it today).
- Aggregate render-time memory for a full ~300-station scan-group project
  is unsolved — see @concurrency-memory.md's "Multi-cloud memory note".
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
