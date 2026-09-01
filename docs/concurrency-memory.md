# Generation concurrency & memory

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
is an unsolved, stated-explicit limitation**: `_load_all_clouds`
resident-loads every cloud as float64 XYZ; 300 cropped stations at a
plausible 10-20M points each is 3-6 **billion** points (70+ GB) — an order
of magnitude past the documented tested ceiling (~225M points / 32 GB).
*Rendering* a fully-merged 300-station project remains unsolved.
