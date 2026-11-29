# Generation concurrency & memory

*Python names below (`*.py`, functions) refer to the old app at the git tag
`last-python`; the Rust code mirrors them (rust-cli/src, rust-gui/src).*


`cloud2section run` defaults to **sequential** (`--jobs 1`) — one image at a
time. The cloud is loaded once and shared, but each section's projection
allocates several GB of transient per-section arrays; running N sections at
once multiplies that working set, which OOM-killed large clouds.

**GUI "Process all" uses `--jobs 0` (auto); "Process selected" and the
background queue stay sequential.** Process all is the slow whole-project
run where parallelism pays off most; the other two are usually 1-2 items or
not time-constrained.

`--jobs 0` = auto, `--jobs N` = N workers. The parallel path uses a
`ProcessPoolExecutor` with the **fork** start method so workers inherit the
cloud copy-on-write via module globals — no pickling of multi-GB arrays.

**`--jobs 0` sizes itself from both CPU cores and available RAM.**
`_default_auto_jobs()` reads `MemAvailable` from `/proc/meminfo`
(`_available_ram_gb()`), reserves `_RAM_GB_RESERVED = 4` GB, budgets a
per-worker GB figure — floored at 1, capped at `_AUTO_JOBS_CEILING = 8`.
Falls back to flat `min(cpu_count, 4)` when `/proc/meminfo` can't be read.

**Two load-bearing rules, don't undo either:**
1. **Must read `MemAvailable`, not `MemTotal`** — total installed RAM
   ignores memory already in use by everything else on a real desktop.
2. **Must budget surface-mode jobs at a higher per-worker figure than
   xray.** `render_mode="surface"` jobs are far more memory-hungry — the
   sort-based rasterize retains the whole in-slab point set for one
   `np.lexsort`. `_default_auto_jobs(has_surface: bool)` budgets every
   worker at `_RAM_GB_PER_JOB_SURFACE = 10` GB when any job in the batch is
   surface mode, vs. `_RAM_GB_PER_JOB_XRAY = 3` GB otherwise (conservative —
   scheduler can't know in advance which worker draws the expensive job).
   A flat budget once crashed a real 20-core/64 GB desktop under
   concurrent workers; the split formula fixed it.

**The flat 3/10 GB figures are only floors (v0.66.1).** A worker's real
render cost grows with the cloud's point count, so each job's budget is
`max(flat floor, bytes/pt × that job's header point count)`
(`cli._job_render_gb`: `_RAM_BYTES_PER_PT_RENDER_SURFACE = 72`,
`_RAM_BYTES_PER_PT_RENDER_XRAY = 24`), and `--jobs 0` sizes the pool off the
batch's largest one. Measured on a real 246M-point, 3-cloud E57 project
(peak RSS minus the ~7 GB shared cloud, each job run alone): full-depth
surface facade ~17 GB, xray plan-with-regions/section ~5.5 GB. The flat
budget picked 5 workers on a 64 GB desktop there (5 × ~17 GB + the cloud)
and the kernel OOM-killed the run at a 57 GB peak; the scaled budget picks
2. Small projects keep their old worker counts (the floor wins). The pool
is sized AFTER the shared cloud is loaded, so `MemAvailable` already
excludes it (fork shares it copy-on-write — paid once, not per worker).

The same render estimate feeds the **streaming decision** (see "Streaming
render" below): a job streams when resident cloud + its render cost would
exceed `_STREAM_RAM_FRACTION` of available RAM — not the resident size
alone, which let that same surface facade (~24 GB real peak) run resident on
a 32 GB laptop and get OOM-killed even sequentially.

**Multi-cloud load writes E57s straight into the shared buffer**
(`cli._fill_e57_into`, v0.66.1): `_load_all_clouds` used to load each cloud
into its own arrays and then copy them into the concatenation buffer,
briefly holding the biggest cloud twice — on that project a plain xray
section peaked at 16.2 GB, now 12.3 GB. LAS/LAZ clouds still go through the
old load-then-copy (no chunked LAS reader yet).

This is a rough heuristic, not a guarantee — unusually fine `cell_size`,
very dense/large clouds, or several huge surface facades landing on workers
simultaneously can still exceed budget; pass an explicit lower `--jobs N`
if so.

`geometry.project_to_plane` computes `points @ axis - (origin @ axis)`
directly instead of materialising a `points - origin` copy, saving several
GB of transient memory per section.

## RAM-bounded chunked projection

Every render in `projection.py` projects + slab-filters the cloud in
**chunks**, not whole-cloud arrays:

- `_chunk_pts()` sizes the chunk from `MemAvailable` (~10% of available
  RAM, clamped to 2M–64M points; 16M fallback off-Linux).
- `_project_filter()` returns only in-slab points as **float32** (u, v, w
  [+ colors]) — plane-relative distances are metres-scale, so float32
  error is < 0.01 mm, irrelevant at ≥ 1 mm pixels. Used by `generate_xray`,
  `generate_surface`, `overlay_section_cut`.
- `generate_xray` builds voxel ids and runs `np.unique` **per chunk**,
  merging per-chunk unique sets at the end — no full-cloud int64 array
  ever exists.
- `generate_surface`'s rasterize deliberately does **not** loop
  chunk-by-chunk (a single global `np.lexsort` over the already
  RAM-bounded retained set) — per-chunk sort-then-merge would need its own
  merge logic for little benefit.

Net effect (measured on a 225M-point cloud): per-section transients went
from ~80–100 B/point (whole-cloud float64 + int64 voxel ids, OOM-killing
32 GB machines) to ~12 B/point retained float32 plus one chunk of
transients. `tests/test_projection.py` asserts the chunked pipeline is
bit-identical to a single-pass run.

The sort-based surface rasterize costs more peak RSS than the old two-pass
approach — an accepted tradeoff for a large (~5x) wall-clock win from far
fewer minor page faults; still comfortably under the documented 32 GB
minimum spec.

## Multi-cloud memory note

`cli._load_all_clouds` loads all clouds **once** into a single concatenated
array plus a per-point `source` tag — **uint16, not uint8** (a scan-group
import can carry up to ~300 clouds; uint8 silently wraps at 256,
misattributing points). `cli._select_subset` returns the full arrays
uncopied when `clouds is None` (all-clouds default keeps the
single-resident-set memory profile); only a disabled-cloud render pays a
small subset-copy cost.

**Aggregate render-time memory for a full ~300-station scan-group project
is solved for xray- and surface-mode jobs on E57 clouds** via the streaming
render path below — `_load_all_clouds` resident-loading every cloud as
float64 XYZ (300 cropped stations at a plausible 10-20M points each is 3-6
**billion** points / 70+ GB, an order of magnitude past the documented
tested ceiling of ~225M points / 32 GB) is simply never invoked for a job
that streams. LAS/LAZ clouds still hit this ceiling — see
docs/known-issues.md's "Aggregate render-time memory" entry for what remains
open.

## Streaming render

- Streamed elements sharing one read (`render::run_stream_jobs`) get their
  pass-2 memory only while their batch is read (`plan_pass2` sizes the grid,
  `alloc_pass2` allocates), and each image is saved as soon as its batch is
  done. Before 0.74.0 every element's grid was allocated at once: PLO (398M
  points, 14 elements at 2 mm) went past 23 GB and was OOM-killed; now 6.6 GB.

`cli.run()` decides **per job**, before loading anything, whether that
job's own clouds would exceed available RAM (same header-only point-count
estimate and `MemAvailable` check the old preflight warning used, just
scoped to one job's clouds instead of the whole project). A job that's
xray- or surface-mode with every cloud `.e57` (`cli._job_can_stream`) and
looks too big renders via `projection.generate_xray_streaming`/
`generate_surface_streaming` instead: it reads its clouds directly from
disk, one bounded chunk at a time (`cli._stream_units`/`_stream_units_by_cloud`
/ `cli.CloudUnitReader` — the same unit/reader machinery `gui.CloudLoader`'s
preview uses, generalized from preview-only names since it's now shared),
and never holds more than one chunk's points resident. `_load_all_clouds`
is then only called for the clouds non-streaming jobs still need (scoped to
their union, not unconditionally every project cloud) — skipped entirely
when every selected job streams.

Because a streaming job re-reads its own cloud file(s) from disk rather
than sharing the once-loaded resident array, `run()` forces `n_jobs = 1`
for the WHOLE batch the moment any job streams (before the fork pool would
otherwise be created) — running N workers each independently re-reading the
same huge file concurrently would thrash disk I/O for no benefit. This only
changes behaviour for `--jobs 0`/explicit `N > 1` ("Process all"); the
default `--jobs 1` and the GUI's `--only <name>` background-queue calls
were already sequential.

`generate_xray_streaming` is a two-pass sibling of the GUI preview's own
`_generate_xray_streaming` (kept frozen — the streaming render intentionally
does NOT reuse or extend it), differing in every place the preview cuts a
corner acceptable for a screen preview but not an exported drawing:
- `w_min`/`w_max` (a facade's slab, a plan's z-range) are required, verbatim
  policy inputs, never derived from the streamed data.
- A real plane `origin` is supported (facades/sections), not assumed zero.
- Bounds come from an **exact sparse histogram** of the in-slab (u, v)
  accumulated across every unit, not the preview's capped reservoir sample
  — a reservoir risks silently under-sampling a real sparse-but-connected
  feature (a chimney) the percentile/connected-range trim exists to
  protect. The histogram uses an absolute 0-anchored bin lattice (so passes/
  units never need to agree on a shared low/high up front), which can
  disagree with the in-memory percentile-based bounds by up to one bin
  width (`_TRIM_BIN_M`, 0.25 m) — `tests/test_projection.py`'s
  `test_streaming_bounds_include_sparse_connected_chimney` gates this.
- Plan regions (per-point z-range override) and a section's cut-overlay
  band are supported, folded into the same two passes rather than costing
  extra cloud reads.
- Tone-mapped via the real `_tonemap_xray`, so `transparent`/
  `dark_background` match the in-memory path exactly.

`tests/test_projection.py`'s `generate_xray_streaming` equivalence tests
pass `clip_percentile=0.0` to isolate the per-chunk projection/mask/voxel-
accumulation logic (asserted bit-identical to `generate_xray`/
`generate_xray_plan_regions`/`overlay_section_cut`) from the bounds-
approximation question above, which has its own dedicated, explicitly-
toleranced test.

**`generate_surface_streaming`** is the surface-mode sibling, same two-pass
shape (exact-histogram bounds pass, then a chunked accumulate pass), and —
unlike xray streaming — its accumulation is **exactly bit-identical** to
the in-memory `generate_surface` (mod the same histogram-bounds
approximation), not just equivalent in spirit. The reason: `generate_surface`
already implements the primitive a chunked merge needs, for its per-cloud
`point_size_overrides` branch (rasterize each cloud independently, then
`take = depth_i > pix_depth`) — applying that across chunks instead of
clouds is a straightforward extension, not a different algorithm (an
earlier, incorrect version of this doc claimed otherwise). The one hard
invariant, stated in the function's docstring: **never dilate inside the
per-unit loop** — `_dilate_points` needs every point within `point_size`
pixels of a pixel present in the same call, and a streaming chunk cuts
through space arbitrarily, so dilating one chunk before merging would seam
at chunk boundaries with no exception to catch it. Pass 2 instead
accumulates a RAW (undilated) depth/rgb buffer per group (one combined
buffer, or one per source cloud when `point_size_overrides` is given —
mirroring `generate_surface`'s own three branches exactly, via a per-unit
`unit_cloud_id` from `cli._stream_units_by_cloud`) and dilates exactly once,
after the last unit. `tests/test_projection.py`'s
`test_generate_surface_streaming_matches_in_memory_with_overrides`
deliberately splits two source clouds into many small chunks over the same
coverage area — the test that would catch a regression to per-chunk
dilation.

Not yet streamed (see docs/known-issues.md): LAS/LAZ clouds (no chunked reader
yet; laspy does expose a native `chunk_iterator()` API for a future
follow-up). A job that can't stream and still looks too big for RAM gets
only the old residual warning.
