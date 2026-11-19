"""
X-ray orthographic projection of point clouds.

Algorithm (same as PointCab's X-ray mode):
  1. Project all points onto the section plane.
  2. Filter: keep only points within the slab (|w| <= slab_depth/2).
  3. Divide the slab depth into n_voxel_layers thin slices.
  4. For each (u, v) pixel cell, count how many distinct depth layers
     contain at least one point. This is the "voxel accumulation" count.
     It evens out scanner density variation (a face 1m away from the scanner
     has 4x the point density of a face 2m away, but both fill the same
     voxel layers).
  5. Apply tone mapping (sqrt scale) and invert: dense = dark, empty = white.

Efficiency:
  All steps use numpy vectorised operations. No Python loop over layers.
  The key trick: encode each point as a 3D voxel index (row, col, layer),
  then np.unique() deduplicates within each voxel, then np.bincount()
  counts occupied layers per 2D cell -- all in O(N log N).

Memory:
  The cloud is projected and slab-filtered in CHUNKS (see _chunk_pts /
  _project_filter), so the float64 projection transients are bounded by the
  chunk size — sized from the machine's available RAM — instead of the whole
  cloud. Only the in-slab points are retained, as float32 (plane-relative
  distances are metres-scale, so float32 stays far below one pixel of error).
  The voxel encoding + dedup and the surface depth buffer are also chunked.
  This is what lets a 200M-point cloud render on a 32 GB laptop: the old
  whole-cloud pipeline peaked at ~80-100 bytes/point of transients per
  section; the chunked one at ~12 bytes/point (the retained float32 u/v/w)
  plus one chunk of transients.
"""

import math
import os

import numpy as np
from PIL import Image

# Optional native core (Rust, `rust/` crate -- stage 1 of
# docs/rust-migration.md). Every function it provides is a drop-in,
# bit-identical replacement for a numpy path below, which stays as the
# fallback (a venv without the Rust toolchain has no module) and as the
# reference the tests compare against. The Flatpak compiles and ships it
# (v0.68.0+). CLOUD2SECTION_NO_RUST=1 forces numpy.
_rust = None
if not os.environ.get("CLOUD2SECTION_NO_RUST"):
    try:
        import c2s_core as _rust
    except ImportError:
        _rust = None

# Rayon threads per native accumulator; 0 = every core. `cli.run()` lowers
# it before forking `--jobs N` workers, so N workers share the cores
# instead of each spawning one thread per core.
_rust_threads = 0


def _new_rust_accumulator(n_cols: int, n_rows: int, n_voxel_layers: int):
    return _rust.XrayAccumulator(n_cols, n_rows, n_voxel_layers, _rust_threads)


_MARGIN_FRAC = 0.10  # proportional margin added to EACH side of the image
_MAX_GRID_CELLS = 400_000_000  # guard against pathologically large grids
# When a render's extent at the requested cell_size would exceed
# _MAX_GRID_CELLS, `_finalize_grid_bounds` coarsens the cell (rounded up to
# _AUTO_COARSEN_STEP_M) just enough to fit, instead of failing the whole job
# (real report: a 128 x 92 m floor plan of a street-scan at 5 mm silently
# never rendered). Callers report the effective cell back to the CLI, which
# warns about it. When the needed cell exceeds BOTH _AUTO_COARSEN_MAX_FACTOR
# x the requested cell AND _AUTO_COARSEN_MAX_M absolute (i.e. the larger of
# the two), the old "Grid too large" error still fires: an extent that big is almost always a coordinate-frame bug (e.g. a
# georeferenced + local cloud mix, see cli._cloud_frame_mismatch), which must
# fail loudly rather than render a meaningless, ultra-coarse image.
_AUTO_COARSEN_STEP_M = 0.0001     # 0.1 mm
_AUTO_COARSEN_MAX_FACTOR = 10.0
_AUTO_COARSEN_MAX_M = 0.05        # 50 mm

# Connected-extent outlier trim (see _connected_range):
_TRIM_BIN_M = 0.25       # histogram bin (m) along each projected axis
_TRIM_MAX_GAP_BINS = 2   # tolerated run of empty bins before the walk stops
_TRIM_MIN_FRAC = 1e-6    # bin occupancy threshold, as a fraction of the points

# ── RAM-adaptive chunking ─────────────────────────────────────────────────────

_MIN_CHUNK_PTS = 2_000_000
_MAX_CHUNK_PTS = 64_000_000
_FALLBACK_CHUNK_PTS = 16_000_000
# Per-point transient bytes inside one chunk of _project_filter: three float64
# projections + mask + the float32 outputs, plus slack for numpy temporaries.
_CHUNK_BYTES_PER_PT = 64
_CHUNK_RAM_FRACTION = 0.10


def _chunk_pts() -> int:
    """Points per processing chunk, sized to ~10% of the RAM available NOW.

    Reads MemAvailable from /proc/meminfo (Linux); on any failure falls back
    to a fixed chunk that keeps transients under ~1 GB. The chunk size only
    bounds *transient* memory — smaller chunks do the same total work, so a
    low-RAM machine just iterates more times instead of getting OOM-killed.
    """
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) * 1024
                    break
            else:
                return _FALLBACK_CHUNK_PTS
    except (OSError, ValueError):
        return _FALLBACK_CHUNK_PTS
    n = int(avail * _CHUNK_RAM_FRACTION / _CHUNK_BYTES_PER_PT)
    return max(_MIN_CHUNK_PTS, min(n, _MAX_CHUNK_PTS))


def _project_filter(
    points: np.ndarray,
    colors: np.ndarray | None,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    w_min: float,
    w_max: float,
    v_clip: tuple[float, float] | None = None,
    source: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray | None, np.ndarray | None]:
    """Project onto the plane and slab-filter, in RAM-bounded chunks.

    Returns (u_f, v_f, w_f, c_f, src_f): float32 plane coordinates of the
    in-slab points, their colors (or None), and their per-point source-cloud
    tag (or None if ``source`` wasn't given) -- used by generate_surface to
    size each cloud's splat footprint independently. ``v_clip`` optionally
    also filters on the in-plane vertical coordinate (used by render_side_view
    to drop Z outliers without copying the cloud).

    (points - origin) @ axis is computed as points @ axis - origin @ axis so
    no (N, 3) shifted copy is ever materialised; per chunk only three float64
    vectors + a mask exist at once.
    """
    ou = float(origin @ u_hat)
    ov = float(origin @ v_hat)
    ow = float(origin @ n_hat)
    chunk = _chunk_pts()
    us: list[np.ndarray] = []
    vs: list[np.ndarray] = []
    ws: list[np.ndarray] = []
    cs: list[np.ndarray] = []
    srcs: list[np.ndarray] = []
    for s in range(0, len(points), chunk):
        c = points[s:s + chunk]
        w = c @ n_hat; w -= ow
        m = (w >= w_min) & (w <= w_max)
        v = c @ v_hat; v -= ov
        if v_clip is not None:
            m &= (v >= v_clip[0]) & (v <= v_clip[1])
        ws.append(w[m].astype(np.float32)); del w
        vs.append(v[m].astype(np.float32)); del v
        u = c @ u_hat; u -= ou
        us.append(u[m].astype(np.float32)); del u
        if colors is not None:
            cs.append(colors[s:s + chunk][m])
        if source is not None:
            srcs.append(source[s:s + chunk][m])
    if not us:
        empty = np.empty(0, dtype=np.float32)
        return empty, empty.copy(), empty.copy(), None, None
    u_f = us[0] if len(us) == 1 else np.concatenate(us)
    v_f = vs[0] if len(vs) == 1 else np.concatenate(vs)
    w_f = ws[0] if len(ws) == 1 else np.concatenate(ws)
    c_f = None
    if colors is not None:
        c_f = cs[0] if len(cs) == 1 else np.concatenate(cs)
    src_f = None
    if source is not None:
        src_f = srcs[0] if len(srcs) == 1 else np.concatenate(srcs)
    return u_f, v_f, w_f, c_f, src_f


def _region_mask(
    u: np.ndarray, v: np.ndarray,
    p1x: float, p1y: float, p2x: float, p2y: float, angle_deg: float,
) -> np.ndarray:
    """Boolean mask of points inside one plan region rectangle.

    `p1`/`p2` are RAW, unnormalised diagonal corners (NOT a pre-sorted min/
    max box) plus `angle_deg` (degrees, CCW from world +X). This is a real
    contract point, not an implementation detail: independently min/maxing
    the x and y of two diagonal corners only produces the correct corner
    pairing when the rectangle is axis-aligned -- for a rotated one it can
    silently give the wrong (even degenerate) extent. Example: a unit
    square rotated 45 degrees has diagonal corners (0, -1.41)/(0, +1.41);
    independently normalising x gives x_min == x_max == 0, a zero-width box.
    See geometry.py's rotated-rectangle helpers for the GUI-side analogue
    (same e1/e2 decomposition, used for painting/bounds instead of testing).

    The angle_deg == 0.0 branch is bit-identical to the pre-rotation
    min()/max() test (same two-float comparison, no reconstruction through
    a center+half-extent division) -- load-bearing for every existing
    unrotated project's exact output, not just an optimisation.
    """
    if angle_deg == 0.0:
        rx_min, rx_max = min(p1x, p2x), max(p1x, p2x)
        ry_min, ry_max = min(p1y, p2y), max(p1y, p2y)
        return (u >= rx_min) & (u <= rx_max) & (v >= ry_min) & (v <= ry_max)
    cx, cy = (p1x + p2x) / 2.0, (p1y + p2y) / 2.0
    dx, dy = p2x - p1x, p2y - p1y
    ca, sa = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    hw = abs(dx * ca + dy * sa) / 2.0       # diagonal decomposed onto the
    hh = abs(-dx * sa + dy * ca) / 2.0      # rectangle's OWN rotated axes
    lx = (u - cx) * ca + (v - cy) * sa      # inverse-rotate points into
    ly = -(u - cx) * sa + (v - cy) * ca     # that local frame
    return (np.abs(lx) <= hw) & (np.abs(ly) <= hh)


def _stream_point_masks(
    u: np.ndarray,
    v: np.ndarray,
    w: np.ndarray,
    w_min: float,
    w_max: float,
    regions: list[tuple[float, float, float, float, float, float, float]] | None,
    cut_half_width: float | None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """Per-unit mask computation shared by both `generate_xray_streaming`
    passes, so bounds (pass 1) and accumulation (pass 2) can never disagree
    on which points are in-slab.

    Returns `(slab_mask, w_min_eff, w_max_eff, cut_mask)`:
      - `w_min_eff`/`w_max_eff` are `None` unless `regions` is given (a
        per-point z-range override via world rectangles, each optionally
        rotated -- see `_region_mask` -- only meaningful when `u, v` are
        world X, Y, i.e. plans; same restriction and `np.where` cascade as
        `generate_xray_plan_regions`).
      - `cut_mask` is `None` unless `cut_half_width` is given (a section's
        cut-overlay band, independent of `slab_mask`/`regions` -- mirrors
        `overlay_section_cut`'s own separate filter).
    """
    if regions:
        w_min_eff = np.full(len(u), w_min, dtype=np.float64)
        w_max_eff = np.full(len(u), w_max, dtype=np.float64)
        for p1x, p1y, p2x, p2y, rangle, rz_bottom, rz_top in regions:
            in_rect = _region_mask(u, v, p1x, p1y, p2x, p2y, rangle)
            w_min_eff = np.where(in_rect, rz_bottom, w_min_eff)
            w_max_eff = np.where(in_rect, rz_top, w_max_eff)
        slab_mask = (w >= w_min_eff) & (w <= w_max_eff)
    else:
        w_min_eff = w_max_eff = None
        slab_mask = (w >= w_min) & (w <= w_max)
    cut_mask = None
    if cut_half_width is not None:
        cut_mask = (w >= -cut_half_width) & (w <= cut_half_width)
    return slab_mask, w_min_eff, w_max_eff, cut_mask


def _accumulate_cut_pixels(
    cut_parts: list[np.ndarray],
    u: np.ndarray,
    v: np.ndarray,
    cut_mask: np.ndarray | None,
    u_min: float,
    v_min: float,
    cell_size: float,
    n_cols: int,
    n_rows: int,
) -> None:
    """Append this unit's deduped, row-flipped cut-band pixel ids to
    `cut_parts` (in place) -- shared pass-2 step for a section's cut overlay
    in both `generate_xray_streaming` and `generate_surface_streaming`, so
    it isn't duplicated between them. No-op if `cut_mask` is `None`/empty."""
    if cut_mask is None or not cut_mask.any():
        return
    u_cut = u[cut_mask]
    v_cut = v[cut_mask]
    col_c = np.clip(((u_cut - u_min) / cell_size).astype(np.int32), 0, n_cols - 1)
    row_c = np.clip(((v_cut - v_min) / cell_size).astype(np.int32), 0, n_rows - 1)
    row_flip = (n_rows - 1) - row_c
    flat = row_flip.astype(np.int64) * n_cols + col_c.astype(np.int64)
    cut_parts.append(np.unique(flat))


def _connected_range(x: np.ndarray) -> tuple[float, float]:
    """Extent of the structure *connected* to the main point mass along one
    projected axis.

    Complements the percentile clip in ``_compute_grid_bounds``: a fixed
    percentile treats any small-count feature as an outlier, which cropped
    real geometry — a chimney above a roof holds far less than 0.1% of a
    facade's in-slab points. Occupancy is walked outward from the densest
    histogram bin and only stops at a run of more than ``_TRIM_MAX_GAP_BINS``
    effectively-empty bins: isolated outliers (birds, stray returns) sit
    beyond an air gap and stay excluded, while sparse-but-connected structure
    survives in full.
    """
    lo, hi = float(x.min()), float(x.max())
    if hi - lo <= _TRIM_BIN_M:
        return lo, hi
    n_bins = int(np.ceil((hi - lo) / _TRIM_BIN_M))
    counts, edges = np.histogram(x, bins=n_bins, range=(lo, hi))
    occupied = counts >= max(4.0, len(x) * _TRIM_MIN_FRAC)
    start = int(np.argmax(counts))
    top = start
    for i in range(start + 1, n_bins):
        if occupied[i]:
            top = i
        elif i - top > _TRIM_MAX_GAP_BINS:
            break
    bottom = start
    for i in range(start - 1, -1, -1):
        if occupied[i]:
            bottom = i
        elif bottom - i > _TRIM_MAX_GAP_BINS:
            break
    return float(edges[bottom]), float(edges[top + 1])


def _compute_grid_bounds(
    u_f: np.ndarray,
    v_f: np.ndarray,
    cell_size: float,
    clip_percentile: float,
    padding_m: float,
) -> tuple[float, float, float, float, int, int, float]:
    """Image bounds + pixel grid size for a set of in-slab (u, v) points.

    Tight extent (optionally outlier-clipped) is expanded by a proportional
    margin (``_MARGIN_FRAC`` of each axis extent, per side) plus any extra
    absolute ``padding_m``.  Returns (u_min, u_max, v_min, v_max, n_cols,
    n_rows, cell_size) -- see `_finalize_grid_bounds` for the last value.
    """
    if clip_percentile > 0.0 and len(u_f) > 100:
        # Union of the percentile bounds and the gap-connected extent per
        # axis: the percentile alone cropped sparse-but-real geometry (a
        # chimney top), the connected extent alone would drop dense detached
        # structure a user may want (a neighbouring wall inside the slab).
        # Together, only points beyond an air gap AND below the percentile
        # are ever clipped — this can never crop more than the old
        # percentile-only clip did.
        cu_min, cu_max = _connected_range(u_f)
        cv_min, cv_max = _connected_range(v_f)
        u_min = min(float(np.percentile(u_f, clip_percentile * 100)), cu_min)
        u_max = max(float(np.percentile(u_f, (1.0 - clip_percentile) * 100)), cu_max)
        v_min = min(float(np.percentile(v_f, clip_percentile * 100)), cv_min)
        v_max = max(float(np.percentile(v_f, (1.0 - clip_percentile) * 100)), cv_max)
    else:
        u_min = float(u_f.min())
        u_max = float(u_f.max())
        v_min = float(v_f.min())
        v_max = float(v_f.max())

    return _finalize_grid_bounds(u_min, u_max, v_min, v_max, cell_size, padding_m)


def fit_cell_size(width_m: float, height_m: float, cell_size: float) -> float:
    """Smallest cell size >= `cell_size` whose pixel grid over a
    `width_m` x `height_m` extent stays within `_MAX_GRID_CELLS` -- returns
    `cell_size` unchanged whenever it already fits. A coarsened value is
    rounded UP to `_AUTO_COARSEN_STEP_M` (a clean "6.6 mm", not
    6.4917...), then nudged up a step at a time until the ceil()'d grid
    really fits. Raises ValueError ("Grid too large") past the
    `_AUTO_COARSEN_MAX_FACTOR`/`_AUTO_COARSEN_MAX_M` ceiling -- see the
    constants' comment for why that still has to fail."""
    def _cells(c: float) -> int:
        return (max(1, int(np.ceil(width_m / c)))
                * max(1, int(np.ceil(height_m / c))))

    n = _cells(cell_size)
    if n <= _MAX_GRID_CELLS:
        return cell_size
    step = _AUTO_COARSEN_STEP_M
    # Whole multiples of `step`, rounded so sections.json gets 0.0065, not
    # 0.006500000000000001.
    k = int(np.ceil(round(cell_size * float(np.sqrt(n / _MAX_GRID_CELLS)) / step, 6)))
    k = max(k, int(np.floor(round(cell_size / step, 6))) + 1)
    fitted = round(k * step, 7)
    while _cells(fitted) > _MAX_GRID_CELLS:
        k += 1
        fitted = round(k * step, 7)
    limit = max(cell_size * _AUTO_COARSEN_MAX_FACTOR, _AUTO_COARSEN_MAX_M)
    if fitted > limit:
        n_cols = max(1, int(np.ceil(width_m / cell_size)))
        n_rows = max(1, int(np.ceil(height_m / cell_size)))
        raise ValueError(
            f"Grid too large: {n_cols} x {n_rows} = {n_cols*n_rows:,} cells "
            f"({width_m:.1f} x {height_m:.1f} m) -- would need a "
            f"{fitted*1000:.1f} mm cell to fit. Check the slab extent and "
            "that every cloud is in the same coordinate frame."
        )
    return float(fitted)


def _finalize_grid_bounds(
    u_min: float, u_max: float, v_min: float, v_max: float,
    cell_size: float, padding_m: float,
) -> tuple[float, float, float, float, int, int, float]:
    """Shared tail of `_compute_grid_bounds`/`_grid_bounds_from_hist`: adds the
    proportional + absolute margin and sizes the pixel grid, auto-coarsening
    the cell (`fit_cell_size`) when the grid would be pathologically large.
    Extracted so the in-memory and streaming bounds paths -- which compute
    the tight (unmargined) extent differently (a resident array vs. a
    running histogram) -- can never diverge on what happens to that extent
    afterward.

    Returns (u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size) -- the
    LAST value is the effective cell size, which every caller must rebind
    and use for projecting points onto this grid (it differs from the
    requested one only when the grid was coarsened)."""
    margin_u = _MARGIN_FRAC * (u_max - u_min) + padding_m
    margin_v = _MARGIN_FRAC * (v_max - v_min) + padding_m
    u_min -= margin_u
    u_max += margin_u
    v_min -= margin_v
    v_max += margin_v

    cell_size = fit_cell_size(u_max - u_min, v_max - v_min, cell_size)
    n_cols = max(1, int(np.ceil((u_max - u_min) / cell_size)))
    n_rows = max(1, int(np.ceil((v_max - v_min) / cell_size)))
    return u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size


def _update_axis_hist(hist: dict[int, int], x: np.ndarray, bin_size: float) -> None:
    """Accumulate exact per-bin occupancy for one chunk/unit into a running
    sparse counter -- bin index = floor(x / bin_size), a lattice anchored at
    0 (not at the caller's eventual min/max), so passes/chunks/units never
    need to agree on a shared lo/hi up front. Used by the streaming bounds
    path (`_grid_bounds_from_hist`) as an exact substitute for the resident
    `np.histogram` call `_connected_range` makes on a full array."""
    if len(x) == 0:
        return
    idx = np.floor(x / bin_size).astype(np.int64)
    uniq, counts = np.unique(idx, return_counts=True)
    for i, c in zip(uniq.tolist(), counts.tolist()):
        hist[i] = hist.get(i, 0) + c


def _connected_range_from_hist(
    hist: dict[int, int], bin_size: float, total_n: int,
) -> tuple[float, float]:
    """Same connected-extent walk as `_connected_range` (see its docstring),
    sourced from an exact sparse histogram accumulated across streamed units
    instead of one resident array. Bin anchoring differs from
    `_connected_range` (an absolute 0-anchored lattice here, vs. one anchored
    at the caller's own min in `_connected_range`), so results can differ by
    up to one bin width from the in-memory path -- verified within `bin_size`
    tolerance by `test_streaming_bounds_include_sparse_connected_chimney`."""
    if not hist:
        return 0.0, 0.0
    keys = sorted(hist)
    lo_bin, hi_bin = keys[0], keys[-1]
    if hi_bin == lo_bin:
        lo = lo_bin * bin_size
        return lo, lo + bin_size
    occupied_threshold = max(4.0, total_n * _TRIM_MIN_FRAC)
    start = max(hist, key=hist.get)  # densest bin
    top = start
    gap = 0
    for b in range(start + 1, hi_bin + 1):
        if hist.get(b, 0) >= occupied_threshold:
            top = b
            gap = 0
        else:
            gap += 1
            if gap > _TRIM_MAX_GAP_BINS:
                break
    bottom = start
    gap = 0
    for b in range(start - 1, lo_bin - 1, -1):
        if hist.get(b, 0) >= occupied_threshold:
            bottom = b
            gap = 0
        else:
            gap += 1
            if gap > _TRIM_MAX_GAP_BINS:
                break
    return float(bottom * bin_size), float((top + 1) * bin_size)


def _percentile_from_hist(
    hist: dict[int, int], bin_size: float, total_n: int, pct: float,
) -> float:
    """Weighted quantile off the cumulative histogram, quantized to
    `bin_size` -- a bounded approximation of `np.percentile` (exact to
    within one bin), used by the streaming bounds path in place of a full
    resident-array percentile call."""
    if not hist or total_n <= 0:
        return 0.0
    target = pct / 100.0 * total_n
    cum = 0
    last_bin = None
    for b in sorted(hist):
        cum += hist[b]
        last_bin = b
        if cum >= target:
            return float(b * bin_size)
    return float((last_bin + 1) * bin_size)


def _grid_bounds_from_hist(
    u_hist: dict[int, int],
    v_hist: dict[int, int],
    u_min_exact: float,
    u_max_exact: float,
    v_min_exact: float,
    v_max_exact: float,
    total_n: int,
    cell_size: float,
    clip_percentile: float,
    padding_m: float,
    bin_size: float = _TRIM_BIN_M,
) -> tuple[float, float, float, float, int, int, float]:
    """Streaming equivalent of `_compute_grid_bounds`: same union-of-
    percentile-and-connected-extent logic, sourced from exact running
    histograms/min/max instead of one resident (u, v) array — see
    `generate_xray_streaming`."""
    if clip_percentile > 0.0 and total_n > 100:
        cu_min, cu_max = _connected_range_from_hist(u_hist, bin_size, total_n)
        cv_min, cv_max = _connected_range_from_hist(v_hist, bin_size, total_n)
        u_min = min(_percentile_from_hist(u_hist, bin_size, total_n, clip_percentile * 100), cu_min)
        u_max = max(_percentile_from_hist(u_hist, bin_size, total_n, (1.0 - clip_percentile) * 100), cu_max)
        v_min = min(_percentile_from_hist(v_hist, bin_size, total_n, clip_percentile * 100), cv_min)
        v_max = max(_percentile_from_hist(v_hist, bin_size, total_n, (1.0 - clip_percentile) * 100), cv_max)
    else:
        u_min, u_max, v_min, v_max = u_min_exact, u_max_exact, v_min_exact, v_max_exact
    return _finalize_grid_bounds(u_min, u_max, v_min, v_max, cell_size, padding_m)


def _auto_cell_size_from_stats(
    n: int,
    du: float,
    dv: float,
    base_cell: float,
    target_pts_per_cell: float = 2.0,
    max_cell: float = 0.10,
) -> float:
    """Shared formula behind `_auto_cell_size` (in-memory) and
    `generate_surface_streaming` (pass-1 exact stats, no resident array):
    size each pixel to hold ~``target_pts_per_cell`` points on average
    (``cell ≈ sqrt(target · area / N)``), so a sparse photogrammetry roof
    gets coarse pixels that the dilation step can connect into a solid
    surface, while a dense facade stays fine. Clamped to
    ``[base_cell, max_cell]`` — it only ever *coarsens* relative to the
    configured ``base_cell``, so dense surfaces are never blurred below the
    project default.
    """
    area = du * dv
    if n < 2 or area <= 0.0:
        return base_cell
    spacing = np.sqrt(target_pts_per_cell * area / n)
    return float(np.clip(spacing, base_cell, max_cell))


def _auto_cell_size(
    u_f: np.ndarray,
    v_f: np.ndarray,
    base_cell: float,
    target_pts_per_cell: float = 2.0,
    max_cell: float = 0.10,
) -> float:
    """Pick a pixel size from in-slab point density for surface renders --
    see `_auto_cell_size_from_stats` for the formula itself."""
    du = float(u_f.max() - u_f.min()) if len(u_f) else 0.0
    dv = float(v_f.max() - v_f.min()) if len(v_f) else 0.0
    return _auto_cell_size_from_stats(
        len(u_f), du, dv, base_cell, target_pts_per_cell, max_cell
    )


def _project_to_pixels(
    u_f: np.ndarray,
    v_f: np.ndarray,
    u_min: float,
    v_min: float,
    cell_size: float,
    n_cols: int,
    n_rows: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Map (u, v) metres to clipped (col_idx, row_idx) pixel indices."""
    col_idx = np.clip(((u_f - u_min) / cell_size).astype(np.int32), 0, n_cols - 1)
    row_idx = np.clip(((v_f - v_min) / cell_size).astype(np.int32), 0, n_rows - 1)
    return col_idx, row_idx


def generate_xray(
    points: np.ndarray,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    cell_size: float,
    w_min: float,
    w_max: float,
    n_voxel_layers: int = 64,
    padding_m: float = 0.0,
    clip_percentile: float = 0.001,
    v_clip: tuple[float, float] | None = None,
    transparent: bool = False,
    dark_background: bool = False,
) -> tuple[Image.Image, float, float, float, float, float]:
    """
    Generate an X-ray orthographic image from a point cloud projection.

    Args:
        points        : (N, 3) float64 point cloud
        origin        : (3,) plane origin
        u_hat         : (3,) horizontal direction on plane (u axis)
        v_hat         : (3,) vertical direction on plane (v axis, = Z for facades)
        n_hat         : (3,) plane normal (depth / slab direction)
        cell_size     : pixel size in metres
        w_min, w_max  : slab extent in the n_hat direction (metres)
                        For facades: -slab_depth/2 .. +slab_depth/2
                        For plans:   z_bottom .. z_top
        n_voxel_layers: number of depth voxel layers for accumulation
        v_clip        : optional (v_min, v_max) filter on the in-plane vertical
                        coordinate (drops outliers without copying the cloud)
        transparent   : if True, output mode='LA' with alpha carrying the
                        density value normally used for lightness (dense =
                        opaque, empty = alpha 0) instead of baking density
                        into an opaque background. There is no blending/
                        anti-aliasing anywhere in this rasterizer (each pixel
                        is one continuous density value, not a compositing
                        result), so this is a lossless reinterpretation of
                        the same data, not an approximation.
        dark_background: selects the ink/paper pair -- `False` (default):
                        dark ink (0) on light paper (255), for light-
                        background viewing; `True`: light ink (255) on dark
                        paper (0), for dark-background viewing. Applies to
                        both the opaque and transparent case: opaque paints
                        the paper colour where density is 0; transparent
                        instead bakes the ink colour into every pixel's grey
                        channel and carries density as alpha only (so the
                        ink itself is a flat fill, not tone-mapped -- there's
                        no "paper" to paint since empty is fully transparent
                        either way).

    Returns:
        img           : PIL Image, mode='L' (opaque, ink-on-paper) or 'LA'
                        (transparent, flat ink colour + density alpha) if
                        `transparent`. Row 0 = top of image = maximum v (up or north)
        u_min, u_max  : extent of the image in u direction (metres)
        v_min, v_max  : extent of the image in v direction (metres)
        cell_size     : the effective pixel size used -- the requested one,
                        or coarser if the grid hit _MAX_GRID_CELLS (see
                        fit_cell_size)

    Raises:
        ValueError if no points are found in the slab, or the grid is too
        large even after auto-coarsening.
    """
    # --- Chunked project + slab filter (RAM-bounded, see _project_filter) ---
    u_f, v_f, w_f, _, _ = _project_filter(
        points, None, origin, u_hat, v_hat, n_hat, w_min, w_max, v_clip
    )

    if len(u_f) == 0:
        raise ValueError(
            f"No points found in slab (w_min={w_min:.3f}, w_max={w_max:.3f}). "
            "Check slab_depth and section placement."
        )

    # --- Grid bounds (outlier clip + proportional margin) ---
    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    accumulate = _xray_accumulate_rust if _rust is not None else _xray_accumulate_numpy
    accumulation = accumulate(
        u_f, v_f, w_f, u_min, v_min, cell_size, n_cols, n_rows,
        n_voxel_layers, w_min, w_max - w_min,
    )

    img = _tonemap_xray(accumulation, transparent, dark_background)
    return img, u_min, u_max, v_min, v_max, cell_size


def _xray_accumulate_numpy(
    u_f: np.ndarray, v_f: np.ndarray, w_f: np.ndarray,
    u_min: float, v_min: float, cell_size: float,
    n_cols: int, n_rows: int, n_voxel_layers: int,
    w_min: float, depth_range: float,
) -> np.ndarray:
    """Occupied-depth-layer count per pixel cell, as a float32
    (n_rows, n_cols) grid (row 0 = minimum v). The numpy reference
    implementation -- `_xray_accumulate_rust` must match it bit for bit."""
    # --- Vectorised voxel accumulation, chunked ---
    # Encode each point as a unique 3D voxel integer
    #   vox = (row * n_cols + col) * n_voxel_layers + layer
    # and deduplicate per chunk (each voxel counted at most once regardless of
    # point density); the final np.unique merges the per-chunk unique sets, so
    # the int64 index transients never span the whole filtered cloud.
    chunk = _chunk_pts()
    uniq_parts: list[np.ndarray] = []
    for s in range(0, len(u_f), chunk):
        col_idx, row_idx = _project_to_pixels(
            u_f[s:s + chunk], v_f[s:s + chunk],
            u_min, v_min, cell_size, n_cols, n_rows,
        )
        vox = row_idx.astype(np.int64) * n_cols + col_idx
        vox *= n_voxel_layers
        if depth_range >= 1e-9:
            vox += np.clip(
                ((w_f[s:s + chunk] - w_min) / depth_range * n_voxel_layers)
                .astype(np.int64),
                0, n_voxel_layers - 1,
            )
        uniq_parts.append(np.unique(vox))
    unique_3d = (uniq_parts[0] if len(uniq_parts) == 1
                 else np.unique(np.concatenate(uniq_parts)))

    # 2D cell index for each unique voxel
    unique_2d = unique_3d // n_voxel_layers

    # Count occupied voxel layers per 2D cell
    accumulation = np.bincount(unique_2d, minlength=n_rows * n_cols)
    accumulation = accumulation[: n_rows * n_cols].reshape(n_rows, n_cols).astype(np.float32)

    return accumulation


def _xray_accumulate_rust(
    u_f: np.ndarray, v_f: np.ndarray, w_f: np.ndarray,
    u_min: float, v_min: float, cell_size: float,
    n_cols: int, n_rows: int, n_voxel_layers: int,
    w_min: float, depth_range: float,
) -> np.ndarray:
    """`_xray_accumulate_numpy` on the native core: one bitmask per cell
    instead of sorting every voxel id, so no per-point int64 transients and
    all cores used. Fed in the same chunks, though the result doesn't
    depend on chunking (bit-OR merge)."""
    acc = _new_rust_accumulator(n_cols, n_rows, n_voxel_layers)
    use_w = depth_range >= 1e-9
    chunk = _chunk_pts()
    for s in range(0, len(u_f), chunk):
        acc.add_chunk(
            np.ascontiguousarray(u_f[s:s + chunk], dtype=np.float32),
            np.ascontiguousarray(v_f[s:s + chunk], dtype=np.float32),
            np.ascontiguousarray(w_f[s:s + chunk], dtype=np.float32) if use_w else None,
            float(u_min), float(v_min), float(cell_size),
            float(w_min), float(depth_range),
        )
    return acc.finish().reshape(n_rows, n_cols)


def _tonemap_xray(
    accumulation: np.ndarray, transparent: bool, dark_background: bool,
) -> Image.Image:
    """Shared tail of generate_xray()/generate_xray_plan_regions(): sqrt
    tone-map an occupied-depth-layer accumulation grid into a PIL Image.
    Kept as one function so the two callers can never tone-map differently.

    sqrt scale: moderate compression, preserves gradation better than log
    for architectural sections (not as aggressive as point cloud terrain
    maps).
    """
    acc_max = float(accumulation.max())
    if acc_max > 0:
        acc_norm = np.sqrt(accumulation / acc_max)
    else:
        acc_norm = accumulation

    # Flip vertically: row 0 = bottom in numpy but we want row 0 = top in image
    # so that v (height or northing) increases upward when displayed
    acc_norm = np.flipud(acc_norm)

    # Ink/paper pair: light background (default) = dark ink (0) on light
    # paper (255); dark background = light ink (255) on dark paper (0).
    ink, paper = (255, 0) if dark_background else (0, 255)

    if transparent:
        # Same density value, reinterpreted as opacity instead of lightness.
        # The grey channel is a flat `ink` fill -- alpha alone carries
        # density (dense=opaque, empty=alpha 0) -- so `ink` must match
        # whatever background this render targets, or it's invisible
        # exactly where it's densest (dark ink on a dark canvas, or vice
        # versa). There is no "paper" here: empty is fully transparent
        # either way, whichever background the ink was chosen for.
        alpha = (acc_norm * 255).astype(np.uint8)
        img_data = np.full((*alpha.shape, 2), ink, dtype=np.uint8)
        img_data[..., 1] = alpha
        return Image.fromarray(img_data, mode="LA")
    # Tone-map between paper (density 0) and ink (density 1). Reduces to
    # the historical `(1 - acc_norm) * 255` when light (ink=0, paper=255).
    img_data = (paper + (ink - paper) * acc_norm).astype(np.uint8)
    return Image.fromarray(img_data, mode="L")


def generate_xray_plan_regions(
    points: np.ndarray,
    z_bottom: float,
    z_top: float,
    regions: list[tuple[float, float, float, float, float, float, float]],
    cell_size: float,
    n_voxel_layers: int = 64,
    padding_m: float = 0.0,
    clip_percentile: float = 0.001,
    transparent: bool = False,
    dark_background: bool = False,
) -> tuple[Image.Image, float, float, float, float, float]:
    """Plan xray render where one or more rectangular XY sub-regions each
    carry their OWN z_bottom/z_top, overriding the plan's global range just
    within that rectangle -- lets one floor plan span mixed ceiling/floor
    heights (e.g. a split-level building, or two wings built at different
    storey heights) as a single composed image instead of forcing one
    uniform slice across the whole footprint.

    `regions` is a list of `(p1x, p1y, p2x, p2y, angle_deg, z_bottom,
    z_top)` tuples, world metres -- `p1`/`p2` are RAW, unnormalised diagonal
    corners (NOT a pre-sorted min/max box: for a rotated rectangle,
    independently normalising x/y loses the corner pairing needed to derive
    the correct extent -- see `_region_mask`) and `angle_deg` rotates that
    rectangle about its own center (0.0 = axis-aligned, matching every
    pre-rotation project exactly). A point inside more than one region's
    rectangle uses whichever region comes LAST in the list (regions are
    conceptually stacked back-to-front, later wins, matching TOML/tree
    order). A point outside every region falls back to the plan's own
    `(z_bottom, z_top)`. Regions only ever change which Z-range test a
    point must pass and which local voxel-depth encoding it uses -- never
    its XY position -- so the accumulation/tone-mapping tail is identical
    to generate_xray (shared via _tonemap_xray).

    A plan is always axis-aligned in world X/Y/Z (u_hat=X, v_hat=Y, n_hat=Z
    -- see generate_xray's u_hat/v_hat/n_hat docs), so this works directly
    off points[:, 0:3] instead of the general project_to_plane machinery
    facades/sections need for an arbitrarily rotated plane.

    generate_xray() itself is completely untouched by this function and
    remains the path for every facade/section render and every plan with
    no regions -- this exists purely to add region support without risking
    that existing, golden-tested path.

    Returns `(img, u_min, u_max, v_min, v_max, cell_size)`, same as
    generate_xray (`cell_size` = the effective one, see `fit_cell_size`).
    """
    if not regions:
        raise ValueError("generate_xray_plan_regions requires at least one region")

    chunk = _chunk_pts()
    u_parts: list[np.ndarray] = []
    v_parts: list[np.ndarray] = []
    w_parts: list[np.ndarray] = []
    wmin_parts: list[np.ndarray] = []
    wmax_parts: list[np.ndarray] = []
    for s in range(0, len(points), chunk):
        x = points[s:s + chunk, 0]
        y = points[s:s + chunk, 1]
        z = points[s:s + chunk, 2]
        # Per-point applicable (w_min, w_max): starts at the plan's global
        # range, overridden by each region a point's XY falls inside, in
        # list order (later regions win on overlap).
        w_min_eff = np.full(len(x), z_bottom, dtype=np.float64)
        w_max_eff = np.full(len(x), z_top, dtype=np.float64)
        for p1x, p1y, p2x, p2y, rangle, rz_bottom, rz_top in regions:
            in_rect = _region_mask(x, y, p1x, p1y, p2x, p2y, rangle)
            w_min_eff = np.where(in_rect, rz_bottom, w_min_eff)
            w_max_eff = np.where(in_rect, rz_top, w_max_eff)
        mask = (z >= w_min_eff) & (z <= w_max_eff)
        if not mask.any():
            continue
        u_parts.append(x[mask].astype(np.float32, copy=False))
        v_parts.append(y[mask].astype(np.float32, copy=False))
        w_parts.append(z[mask].astype(np.float32, copy=False))
        wmin_parts.append(w_min_eff[mask].astype(np.float32, copy=False))
        wmax_parts.append(w_max_eff[mask].astype(np.float32, copy=False))

    if not u_parts:
        raise ValueError(
            f"No points found across the plan's slab or any region "
            f"(z_bottom={z_bottom:.3f}, z_top={z_top:.3f})."
        )
    u_f = np.concatenate(u_parts) if len(u_parts) > 1 else u_parts[0]
    v_f = np.concatenate(v_parts) if len(v_parts) > 1 else v_parts[0]
    w_f = np.concatenate(w_parts) if len(w_parts) > 1 else w_parts[0]
    w_min_f = np.concatenate(wmin_parts) if len(wmin_parts) > 1 else wmin_parts[0]
    w_max_f = np.concatenate(wmax_parts) if len(wmax_parts) > 1 else wmax_parts[0]
    del u_parts, v_parts, w_parts, wmin_parts, wmax_parts

    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    accumulate = (
        _xray_regions_accumulate_rust if _rust is not None
        else _xray_regions_accumulate_numpy
    )
    accumulation = accumulate(
        u_f, v_f, w_f, w_min_f, w_max_f, u_min, v_min, cell_size,
        n_cols, n_rows, n_voxel_layers,
    )

    img = _tonemap_xray(accumulation, transparent, dark_background)
    return img, u_min, u_max, v_min, v_max, cell_size


def _xray_regions_accumulate_numpy(
    u_f: np.ndarray, v_f: np.ndarray, w_f: np.ndarray,
    w_min_f: np.ndarray, w_max_f: np.ndarray,
    u_min: float, v_min: float, cell_size: float,
    n_cols: int, n_rows: int, n_voxel_layers: int,
) -> np.ndarray:
    """`_xray_accumulate_numpy` with a PER-POINT depth range (plan regions).
    The numpy reference -- `_xray_regions_accumulate_rust` must match it bit
    for bit."""
    depth_range_f = np.maximum(w_max_f - w_min_f, 1e-9)
    layer = np.clip(
        ((w_f - w_min_f) / depth_range_f * n_voxel_layers).astype(np.int64),
        0, n_voxel_layers - 1,
    )
    col_idx, row_idx = _project_to_pixels(u_f, v_f, u_min, v_min, cell_size, n_cols, n_rows)
    vox = (row_idx.astype(np.int64) * n_cols + col_idx) * n_voxel_layers + layer
    unique_2d = np.unique(vox) // n_voxel_layers
    accumulation = np.bincount(unique_2d, minlength=n_rows * n_cols)
    return accumulation[: n_rows * n_cols].reshape(n_rows, n_cols).astype(np.float32)


def _xray_regions_accumulate_rust(
    u_f: np.ndarray, v_f: np.ndarray, w_f: np.ndarray,
    w_min_f: np.ndarray, w_max_f: np.ndarray,
    u_min: float, v_min: float, cell_size: float,
    n_cols: int, n_rows: int, n_voxel_layers: int,
) -> np.ndarray:
    """`_xray_regions_accumulate_numpy` on the native core."""
    acc = _new_rust_accumulator(n_cols, n_rows, n_voxel_layers)
    chunk = _chunk_pts()
    f32 = lambda a: np.ascontiguousarray(a[s:s + chunk], dtype=np.float32)  # noqa: E731
    for s in range(0, len(u_f), chunk):
        acc.add_chunk_ranges(
            f32(u_f), f32(v_f), f32(w_f), f32(w_min_f), f32(w_max_f),
            float(u_min), float(v_min), float(cell_size),
        )
    return acc.finish().reshape(n_rows, n_cols)


def render_top_view(
    points: np.ndarray,
    cell_size: float = 0.02,
    n_voxel_layers: int = 64,
) -> tuple["Image.Image", float, float, float, float]:
    """X-ray looking straight down (n_hat=Z). Returns (img, x_min, x_max, y_min, y_max)."""
    origin = np.zeros(3)
    u_hat  = np.array([1.0, 0.0, 0.0])
    v_hat  = np.array([0.0, 1.0, 0.0])
    n_hat  = np.array([0.0, 0.0, 1.0])
    z_min  = float(points[:, 2].min())
    z_max  = float(points[:, 2].max())
    img, u_min, u_max, v_min, v_max, _cell = generate_xray(
        points, origin, u_hat, v_hat, n_hat, cell_size, z_min, z_max, n_voxel_layers
    )
    return img, u_min, u_max, v_min, v_max


# ── Per-file streaming preview render (no whole-project resident array) ──────
#
# render_top_view/render_side_view above take one already-concatenated (N,3)
# array — fine for a handful of clouds, but a scan-group import of ~300
# terrestrial stations means concatenating every station's full-resolution
# points into one float64 array first: 3-6 billion points at a plausible
# 10-20M points/station, tens of GB, well past a normal laptop (this is the
# same aggregate-memory ceiling CLAUDE.md documents as unsolved for the final
# per-section render — see cli._load_all_clouds). The GUI's own top/side
# preview doesn't need that: it's for on-screen orientation, not measurement,
# so it can afford to read each file once, fold it into a shared accumulator,
# and drop it before touching the next file — bounding memory to one file's
# points instead of the whole project's.
#
# Two-pass, per file:
#   1. bounds pass: track the TRUE running min/max of the depth axis (w) —
#      cheap, exact, no sampling error — plus an evenly-strided reservoir
#      sample of (u, v) from every file (capped total size, so it stays flat
#      regardless of file count). The reservoir feeds the existing
#      `_compute_grid_bounds` percentile/connected-range trim — an
#      approximation of the true distribution rather than the exact one
#      `generate_xray` computes from every point, acceptable for a preview.
#   2. accumulation pass: re-read each file (points are not cached from pass
#      1 — keeping them would defeat the point) and run the same chunked
#      voxel-id encoding + `np.unique` dedup `generate_xray` already does
#      per array-chunk, just chunked by FILE instead. The per-file unique-id
#      arrays are periodically re-merged (`_STREAM_MERGE_EVERY` files) so the
#      pending list can't grow past a bounded size. Because dedup happens on
#      voxel ids (bounded by grid_cells x n_voxel_layers) rather than on raw
#      points, the FINAL merge is exact — two overlapping scan stations
#      hitting the same voxel still count once, unlike a naive per-file
#      count-and-sum.
_STREAM_RESERVOIR_CAP = 3_000_000
_STREAM_MERGE_EVERY = 16


def generate_xray_streaming(
    load_fn,
    units: list,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    cell_size: float,
    w_min: float,
    w_max: float,
    n_voxel_layers: int = 64,
    padding_m: float = 0.0,
    clip_percentile: float = 0.001,
    regions: list[tuple[float, float, float, float, float, float, float]] | None = None,
    cut_half_width: float | None = None,
    transparent: bool = False,
    dark_background: bool = False,
    progress_cb=None,
) -> tuple[Image.Image, float, float, float, float, float, np.ndarray | None]:
    """Full-resolution streaming equivalent of `generate_xray`/
    `generate_xray_plan_regions`, for a cloud too large to hold resident in
    RAM. Reads `units` (see `cli._stream_units`) one at a time via
    `load_fn(unit) -> (N,3) float64`, twice (pass 1 finds exact grid bounds,
    pass 2 accumulates), never holding more than one unit's points resident
    at once.

    This is a sibling of the GUI preview's `_generate_xray_streaming` (kept
    frozen -- do not extend it instead of this function; broadening its
    contract risks the preview picking up render-path assumptions it
    doesn't need), sharing only the chunking/dedup primitives, not its
    simplifications:
      - `w_min`/`w_max` are REQUIRED, verbatim POLICY inputs (a facade's
        slab, a plan's z-range) -- NEVER derived from the streamed data.
        Getting this wrong would silently change voxel-layer encoding
        relative to every golden-tested in-memory render.
      - `origin` is a real plane origin (facades/sections use a nonzero
        one); the preview assumes zero.
      - Bounds come from an EXACT sparse histogram of the in-slab (u, v)
        accumulated across every unit (`_grid_bounds_from_hist`), not a
        capped reservoir sample -- a reservoir risks silently under-
        sampling a real sparse-but-connected feature (a chimney) that the
        percentile/connected-range trim exists to protect. Acceptable for a
        screen preview; not for an exported drawing.
      - `regions` (plan-only, world rectangles each optionally rotated --
        same restriction and tuple shape as `generate_xray_plan_regions`)
        and `cut_half_width` (a section's cut-overlay band) are supported;
        the preview has neither.
      - Tone-mapped via the real `_tonemap_xray`, so `transparent`/
        `dark_background` match the in-memory path exactly (the preview's
        `_tonemap_streamed_voxels` is opaque/light-background only).

    Returns `(img, u_min, u_max, v_min, v_max, cell_size, cut_pixels)`
    (`cell_size` = the effective one, see `fit_cell_size`). `cut_pixels`,
    when `cut_half_width` was given, is a deduped array of row-flipped,
    image-space pixel ids ready for `_paint_cut_pixels` -- `None` otherwise.

    Every unit must be read exactly once per pass, in the same order both
    passes use -- see `cli.CloudUnitReader`'s docstring: this libE57Format
    build's forward-only reader desyncs SILENTLY (no exception) if a unit is
    ever skipped.
    """
    if not units:
        raise ValueError("No cloud units to render.")
    ou = float(origin @ u_hat)
    ov = float(origin @ v_hat)
    ow = float(origin @ n_hat)
    n_units = len(units)

    # --- Pass 1: exact bounds (sparse histogram + running min/max) ---
    u_hist: dict[int, int] = {}
    v_hist: dict[int, int] = {}
    u_min_exact = u_max_exact = v_min_exact = v_max_exact = None
    total_n = 0
    for i, unit in enumerate(units):
        if progress_cb:
            progress_cb(i, 2 * n_units)
        pts = load_fn(unit)
        u = pts @ u_hat; u -= ou
        v = pts @ v_hat; v -= ov
        w = pts @ n_hat; w -= ow
        del pts
        slab_mask, _, _, _ = _stream_point_masks(u, v, w, w_min, w_max, regions, None)
        u_s = u[slab_mask]
        v_s = v[slab_mask]
        del u, v, w, slab_mask
        if len(u_s):
            _update_axis_hist(u_hist, u_s, _TRIM_BIN_M)
            _update_axis_hist(v_hist, v_s, _TRIM_BIN_M)
            fu_min, fu_max = float(u_s.min()), float(u_s.max())
            fv_min, fv_max = float(v_s.min()), float(v_s.max())
            u_min_exact = fu_min if u_min_exact is None else min(u_min_exact, fu_min)
            u_max_exact = fu_max if u_max_exact is None else max(u_max_exact, fu_max)
            v_min_exact = fv_min if v_min_exact is None else min(v_min_exact, fv_min)
            v_max_exact = fv_max if v_max_exact is None else max(v_max_exact, fv_max)
            total_n += len(u_s)
        del u_s, v_s

    if total_n == 0:
        raise ValueError(
            f"No points found in slab (w_min={w_min:.3f}, w_max={w_max:.3f}). "
            "Check slab_depth and section placement."
        )
    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _grid_bounds_from_hist(
        u_hist, v_hist, u_min_exact, u_max_exact, v_min_exact, v_max_exact,
        total_n, cell_size, clip_percentile, padding_m,
    )
    del u_hist, v_hist

    # --- Pass 2: re-stream, chunk, encode+dedup voxel ids (xray) and,
    # if requested, cut-band pixel ids (section cut overlay) ---
    depth_range = w_max - w_min
    uniq_parts: list[np.ndarray] = []
    cut_parts: list[np.ndarray] | None = [] if cut_half_width is not None else None
    # Native core: one accumulator for the whole stream (bit-OR merge, so it
    # needs no periodic np.unique merging and no per-point id arrays).
    acc = _new_rust_accumulator(n_cols, n_rows, n_voxel_layers) if _rust is not None else None

    def _merge():
        nonlocal uniq_parts
        if len(uniq_parts) > 1:
            uniq_parts = [np.unique(np.concatenate(uniq_parts))]

    def _merge_cut():
        nonlocal cut_parts
        if cut_parts is not None and len(cut_parts) > 1:
            cut_parts = [np.unique(np.concatenate(cut_parts))]

    for i, unit in enumerate(units):
        if progress_cb:
            progress_cb(n_units + i, 2 * n_units)
        pts = load_fn(unit)
        u = pts @ u_hat; u -= ou
        v = pts @ v_hat; v -= ov
        w = pts @ n_hat; w -= ow
        del pts
        slab_mask, w_min_eff, w_max_eff, cut_mask = _stream_point_masks(
            u, v, w, w_min, w_max, regions, cut_half_width,
        )
        u_s = u[slab_mask].astype(np.float32)
        v_s = v[slab_mask].astype(np.float32)
        w_s = w[slab_mask].astype(np.float32)
        if regions:
            w_min_s = w_min_eff[slab_mask].astype(np.float32)
            w_max_s = w_max_eff[slab_mask].astype(np.float32)
        if cut_parts is not None:
            _accumulate_cut_pixels(
                cut_parts, u, v, cut_mask, u_min, v_min, cell_size, n_cols, n_rows,
            )
        del u, v, w, slab_mask, cut_mask

        chunk = _chunk_pts()
        for s in range(0, len(u_s) if acc is not None else 0, chunk):
            sl = slice(s, s + chunk)
            if regions:
                acc.add_chunk_ranges(
                    u_s[sl], v_s[sl], w_s[sl], w_min_s[sl], w_max_s[sl],
                    float(u_min), float(v_min), float(cell_size),
                )
            else:
                acc.add_chunk(
                    u_s[sl], v_s[sl], w_s[sl] if depth_range >= 1e-9 else None,
                    float(u_min), float(v_min), float(cell_size),
                    float(w_min), float(depth_range),
                )
        for s in range(0, len(u_s) if acc is None else 0, chunk):
            col_idx, row_idx = _project_to_pixels(
                u_s[s:s + chunk], v_s[s:s + chunk],
                u_min, v_min, cell_size, n_cols, n_rows,
            )
            vox = row_idx.astype(np.int64) * n_cols + col_idx
            vox *= n_voxel_layers
            if regions:
                dr = np.maximum(w_max_s[s:s + chunk] - w_min_s[s:s + chunk], 1e-9)
                vox += np.clip(
                    ((w_s[s:s + chunk] - w_min_s[s:s + chunk]) / dr * n_voxel_layers)
                    .astype(np.int64),
                    0, n_voxel_layers - 1,
                )
            elif depth_range >= 1e-9:
                vox += np.clip(
                    ((w_s[s:s + chunk] - w_min) / depth_range * n_voxel_layers)
                    .astype(np.int64),
                    0, n_voxel_layers - 1,
                )
            uniq_parts.append(np.unique(vox))
        del u_s, v_s, w_s
        if regions:
            del w_min_s, w_max_s

        if (i + 1) % _STREAM_MERGE_EVERY == 0:
            _merge()
            _merge_cut()
    _merge()
    _merge_cut()

    if acc is not None:
        accumulation = acc.finish().reshape(n_rows, n_cols)
    else:
        unique_3d = uniq_parts[0] if uniq_parts else np.empty(0, dtype=np.int64)
        unique_2d = unique_3d // n_voxel_layers
        accumulation = np.bincount(unique_2d, minlength=n_rows * n_cols)
        accumulation = accumulation[: n_rows * n_cols].reshape(n_rows, n_cols).astype(np.float32)
    img = _tonemap_xray(accumulation, transparent, dark_background)

    cut_pixels = None
    if cut_parts is not None:
        cut_pixels = cut_parts[0] if cut_parts else np.empty(0, dtype=np.int64)

    if progress_cb:
        progress_cb(2 * n_units, 2 * n_units)
    return img, u_min, u_max, v_min, v_max, cell_size, cut_pixels


def _stream_reservoir_sample(u: np.ndarray, v: np.ndarray, cap: int) -> tuple[np.ndarray, np.ndarray]:
    """Evenly-strided (not random) sub-sample of up to `cap` points — deterministic,
    and spreads the sample across the whole file rather than clustering."""
    n = len(u)
    if n <= cap:
        return u, v
    idx = np.linspace(0, n - 1, num=cap).astype(np.int64)
    return u[idx], v[idx]


def _tonemap_streamed_voxels(
    unique_3d: np.ndarray, n_voxel_layers: int, n_rows: int, n_cols: int,
) -> "Image.Image":
    """Shared final step for every streaming render: `unique_3d` is the fully
    merged, deduplicated set of occupied (row, col, layer) voxel ids (see
    `_generate_xray_streaming`/`render_top_and_side_streaming`) — turn it
    into the same sqrt-tone-mapped 8-bit greyscale image `generate_xray`
    produces, without a v_min/`transparent`/`dark_background` mode (the
    preview is always a plain opaque light-background render)."""
    if len(unique_3d) == 0:
        raise ValueError("No points found.")
    unique_2d = unique_3d // n_voxel_layers
    accumulation = np.bincount(unique_2d, minlength=n_rows * n_cols)
    accumulation = accumulation[: n_rows * n_cols].reshape(n_rows, n_cols).astype(np.float32)
    return _tonemap_preview_accumulation(accumulation)


def _tonemap_preview_accumulation(accumulation: np.ndarray) -> "Image.Image":
    """Tone-map half of `_tonemap_streamed_voxels`, from a float32
    occupied-layer-count grid (what the native accumulator returns).
    An all-zero grid means no point was accumulated at all -- same "No
    points found." as an empty voxel set (every point sets >= 1 layer)."""
    acc_max = float(accumulation.max()) if accumulation.size else 0.0
    if acc_max == 0.0:
        raise ValueError("No points found.")
    acc_norm = np.sqrt(accumulation / acc_max) if acc_max > 0 else accumulation
    acc_norm = np.flipud(acc_norm)
    img_data = (255 * (1.0 - acc_norm)).astype(np.uint8)
    return Image.fromarray(img_data, mode="L")


class _StreamVoxels:
    """One streaming X-ray grid's voxel accumulation, fed chunk by chunk:
    the native accumulator when built (bit-OR merge, no per-point ids, no
    periodic np.unique merges), else the numpy reference (per-chunk
    np.unique + periodic merge). Both give the identical preview image."""

    def __init__(self, n_cols: int, n_rows: int, n_voxel_layers: int,
                 u_min: float, v_min: float, cell_size: float,
                 w_min: float, depth_range: float):
        self.n_cols, self.n_rows, self.n_layers = n_cols, n_rows, n_voxel_layers
        self.u_min, self.v_min, self.cell = u_min, v_min, cell_size
        self.w_min, self.depth_range = w_min, depth_range
        self.acc = (_new_rust_accumulator(n_cols, n_rows, n_voxel_layers)
                    if _rust is not None else None)
        self.parts: list[np.ndarray] = []

    def add(self, u: np.ndarray, v: np.ndarray, w: np.ndarray) -> None:
        use_w = self.depth_range >= 1e-9
        if self.acc is not None:
            self.acc.add_chunk(
                np.ascontiguousarray(u, dtype=np.float32),
                np.ascontiguousarray(v, dtype=np.float32),
                np.ascontiguousarray(w, dtype=np.float32) if use_w else None,
                float(self.u_min), float(self.v_min), float(self.cell),
                float(self.w_min), float(self.depth_range),
            )
            return
        col, row = _project_to_pixels(
            u, v, self.u_min, self.v_min, self.cell, self.n_cols, self.n_rows,
        )
        vox = row.astype(np.int64) * self.n_cols + col
        vox *= self.n_layers
        if use_w:
            vox += np.clip(
                ((w - self.w_min) / self.depth_range * self.n_layers).astype(np.int64),
                0, self.n_layers - 1,
            )
        self.parts.append(np.unique(vox))

    def merge(self) -> None:
        if len(self.parts) > 1:
            self.parts = [np.unique(np.concatenate(self.parts))]

    def image(self) -> "Image.Image":
        if self.acc is not None:
            return _tonemap_preview_accumulation(
                self.acc.finish().reshape(self.n_rows, self.n_cols))
        self.merge()
        unique_3d = self.parts[0] if self.parts else np.empty(0, dtype=np.int64)
        return _tonemap_streamed_voxels(unique_3d, self.n_layers, self.n_rows, self.n_cols)


def _generate_xray_streaming(
    load_fn,
    files: list,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    cell_size: float,
    n_voxel_layers: int = 64,
    clip_percentile: float = 0.001,
    padding_m: float = 0.0,
    reservoir_cap: int = _STREAM_RESERVOIR_CAP,
    progress_cb=None,
) -> tuple["Image.Image", float, float, float, float]:
    """Streaming equivalent of `generate_xray` for a flat (no slab) full-depth
    projection: reads `files` one at a time via `load_fn(path) -> (N,3) float64`,
    never holding more than one file's points (plus the bounded reservoir/voxel
    accumulator) at once. `origin` is always the zero vector here (both callers
    below use it) so the per-axis dot product needs no origin subtraction.

    Single-view utility, kept for a caller that only wants one of the two
    views — the GUI's own preview loader wants both together and uses
    `render_top_and_side_streaming` instead, which reads each file only
    ONCE per pass (2 reads/file total) rather than the 4 reads/file two
    independent calls to this function would cost.
    """
    if not files:
        raise ValueError("No files to render.")
    n_files = len(files)
    per_file_cap = max(1, reservoir_cap // n_files)

    # --- Pass 1: exact w range + reservoir sample of (u, v) ---
    w_min = w_max = None
    u_res_parts: list[np.ndarray] = []
    v_res_parts: list[np.ndarray] = []
    for i, f in enumerate(files):
        if progress_cb:
            progress_cb(i, 2 * n_files)
        pts = load_fn(f)
        w = pts @ n_hat
        fw_min = float(w.min()); fw_max = float(w.max())
        w_min = fw_min if w_min is None else min(w_min, fw_min)
        w_max = fw_max if w_max is None else max(w_max, fw_max)
        u = pts @ u_hat
        v = pts @ v_hat
        ru, rv = _stream_reservoir_sample(u, v, per_file_cap)
        u_res_parts.append(ru.astype(np.float32, copy=True))
        v_res_parts.append(rv.astype(np.float32, copy=True))
        del pts, u, v, w

    u_res = u_res_parts[0] if len(u_res_parts) == 1 else np.concatenate(u_res_parts)
    v_res = v_res_parts[0] if len(v_res_parts) == 1 else np.concatenate(v_res_parts)
    del u_res_parts, v_res_parts
    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _compute_grid_bounds(
        u_res, v_res, cell_size, clip_percentile, padding_m
    )
    del u_res, v_res

    # --- Pass 2: re-read each file, encode + dedup voxel ids, merge periodically ---
    grid = _StreamVoxels(n_cols, n_rows, n_voxel_layers, u_min, v_min, cell_size,
                         w_min, w_max - w_min)
    for i, f in enumerate(files):
        if progress_cb:
            progress_cb(n_files + i, 2 * n_files)
        pts = load_fn(f)
        u_f = (pts @ u_hat).astype(np.float32)
        v_f = (pts @ v_hat).astype(np.float32)
        w_f = (pts @ n_hat).astype(np.float32)
        del pts
        chunk = _chunk_pts()
        for s in range(0, len(u_f), chunk):
            grid.add(u_f[s:s + chunk], v_f[s:s + chunk], w_f[s:s + chunk])
        del u_f, v_f, w_f
        if (i + 1) % _STREAM_MERGE_EVERY == 0:
            grid.merge()
    img = grid.image()
    if progress_cb:
        progress_cb(2 * n_files, 2 * n_files)
    return img, u_min, u_max, v_min, v_max


def render_top_view_streaming(
    load_fn, files: list, cell_size: float = 0.02, n_voxel_layers: int = 64,
    progress_cb=None,
) -> tuple["Image.Image", float, float, float, float]:
    """Streaming equivalent of `render_top_view` — see `_generate_xray_streaming`."""
    u_hat = np.array([1.0, 0.0, 0.0])
    v_hat = np.array([0.0, 1.0, 0.0])
    n_hat = np.array([0.0, 0.0, 1.0])
    return _generate_xray_streaming(
        load_fn, files, u_hat, v_hat, n_hat, cell_size, n_voxel_layers,
        progress_cb=progress_cb,
    )


def render_side_view_streaming(
    load_fn, files: list, cell_size: float = 0.02, n_voxel_layers: int = 64,
    progress_cb=None,
) -> tuple["Image.Image", float, float, float, float]:
    """Streaming equivalent of `render_side_view` — see `_generate_xray_streaming`.

    Unlike `render_side_view`, this does not compute a separate percentile/
    connected-range Z-outlier `v_clip` pre-filter — `_compute_grid_bounds`
    already trims the image bounds the same way from the (u, v) reservoir
    sample, so an outlier is clamped into the edge row instead of being
    excluded outright. A cosmetic difference only (a preview, never exported).
    """
    u_hat = np.array([1.0, 0.0, 0.0])
    v_hat = np.array([0.0, 0.0, 1.0])
    n_hat = np.array([0.0, 1.0, 0.0])
    return _generate_xray_streaming(
        load_fn, files, u_hat, v_hat, n_hat, cell_size, n_voxel_layers,
        progress_cb=progress_cb,
    )


def render_top_and_side_streaming(
    load_fn,
    files: list,
    cell_size: float = 0.02,
    n_voxel_layers: int = 64,
    clip_percentile: float = 0.001,
    padding_m: float = 0.0,
    reservoir_cap: int = _STREAM_RESERVOIR_CAP,
    progress_cb=None,
) -> tuple["Image.Image", tuple, "Image.Image", tuple]:
    """Streaming top AND side view together, reading each file only ONCE per
    pass (2 reads/file total) instead of the 4 reads/file that calling
    `render_top_view_streaming` + `render_side_view_streaming` independently
    would cost — both views share the same x axis and the same two passes'
    worth of file I/O; the GUI's preview loader is the only real caller and
    always wants both at once. Returns
    (top_img, (tu_min, tu_max, tv_min, tv_max), side_img, (su_min, su_max, sv_min, sv_max)),
    matching `render_top_view_streaming`/`render_side_view_streaming`'s own
    per-view return shape.

    `progress_cb(done, total)` runs 0..2*n_files across the WHOLE call (both
    passes, both views combined) — there is only one shared bounds pass and
    one shared accumulation pass, unlike two independent single-view calls.
    """
    if not files:
        raise ValueError("No files to render.")
    n_files = len(files)
    per_file_cap = max(1, reservoir_cap // n_files)

    # --- Pass 1: exact z range (top's depth axis) + exact y range (side's
    # depth axis) + one shared reservoir sample of (x, y, z) ---
    z_min = z_max = y_min = y_max = None
    x_res_parts: list[np.ndarray] = []
    y_res_parts: list[np.ndarray] = []
    z_res_parts: list[np.ndarray] = []
    for i, f in enumerate(files):
        if progress_cb:
            progress_cb(i, 2 * n_files)
        pts = load_fn(f)
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        fz_min, fz_max = float(z.min()), float(z.max())
        fy_min, fy_max = float(y.min()), float(y.max())
        z_min = fz_min if z_min is None else min(z_min, fz_min)
        z_max = fz_max if z_max is None else max(z_max, fz_max)
        y_min = fy_min if y_min is None else min(y_min, fy_min)
        y_max = fy_max if y_max is None else max(y_max, fy_max)
        n = len(x)
        if n <= per_file_cap:
            rx, ry, rz = x, y, z
        else:
            idx = np.linspace(0, n - 1, num=per_file_cap).astype(np.int64)
            rx, ry, rz = x[idx], y[idx], z[idx]
        x_res_parts.append(rx.astype(np.float32, copy=True))
        y_res_parts.append(ry.astype(np.float32, copy=True))
        z_res_parts.append(rz.astype(np.float32, copy=True))
        del pts, x, y, z

    x_res = x_res_parts[0] if len(x_res_parts) == 1 else np.concatenate(x_res_parts)
    y_res = y_res_parts[0] if len(y_res_parts) == 1 else np.concatenate(y_res_parts)
    z_res = z_res_parts[0] if len(z_res_parts) == 1 else np.concatenate(z_res_parts)
    del x_res_parts, y_res_parts, z_res_parts
    tu_min, tu_max, tv_min, tv_max, t_cols, t_rows, t_cell = _compute_grid_bounds(
        x_res, y_res, cell_size, clip_percentile, padding_m
    )
    su_min, su_max, sv_min, sv_max, s_cols, s_rows, s_cell = _compute_grid_bounds(
        x_res, z_res, cell_size, clip_percentile, padding_m
    )
    del x_res, y_res, z_res

    # --- Pass 2: re-read each file once, encode + dedup voxel ids for BOTH
    # grids from the same loaded points, merge periodically ---
    top = _StreamVoxels(t_cols, t_rows, n_voxel_layers, tu_min, tv_min, t_cell,
                        z_min, z_max - z_min)
    side = _StreamVoxels(s_cols, s_rows, n_voxel_layers, su_min, sv_min, s_cell,
                         y_min, y_max - y_min)
    for i, f in enumerate(files):
        if progress_cb:
            progress_cb(n_files + i, 2 * n_files)
        pts = load_fn(f)
        x_f = pts[:, 0].astype(np.float32)
        y_f = pts[:, 1].astype(np.float32)
        z_f = pts[:, 2].astype(np.float32)
        del pts
        chunk = _chunk_pts()
        for s in range(0, len(x_f), chunk):
            xs, ys, zs = x_f[s:s + chunk], y_f[s:s + chunk], z_f[s:s + chunk]
            top.add(xs, ys, zs)
            side.add(xs, zs, ys)
        del x_f, y_f, z_f
        if (i + 1) % _STREAM_MERGE_EVERY == 0:
            top.merge()
            side.merge()

    top_img = top.image()
    side_img = side.image()
    if progress_cb:
        progress_cb(2 * n_files, 2 * n_files)
    return (
        top_img, (tu_min, tu_max, tv_min, tv_max),
        side_img, (su_min, su_max, sv_min, sv_max),
    )


def render_side_view(
    points: np.ndarray,
    cell_size: float = 0.02,
    n_voxel_layers: int = 64,
) -> tuple["Image.Image", float, float, float, float]:
    """X-ray looking along +Y (n_hat=Y). Returns (img, x_min, x_max, z_min, z_max)."""
    origin = np.zeros(3)
    u_hat  = np.array([1.0, 0.0, 0.0])
    v_hat  = np.array([0.0, 0.0, 1.0])
    n_hat  = np.array([0.0, 1.0, 0.0])
    y_min  = float(points[:, 1].min())
    y_max  = float(points[:, 1].max())
    # Clip Z to exclude outlier points (birds, scanner targets) that would
    # otherwise create large empty areas above the building. Passed as a
    # v_clip filter instead of copying the (multi-GB) cloud. Same union as
    # _compute_grid_bounds: the quantile alone cropped a chimney top (real,
    # connected, but < 0.01% of the points), so extend it to everything
    # gap-connected to the main mass.
    z_conn = _connected_range(points[:, 2])
    z_lo = min(float(np.quantile(points[:, 2], 0.0001)), z_conn[0])
    z_hi = max(float(np.quantile(points[:, 2], 0.9999)), z_conn[1])
    img, u_min, u_max, v_min, v_max, _cell = generate_xray(
        points, origin, u_hat, v_hat, n_hat, cell_size, y_min, y_max,
        n_voxel_layers, v_clip=(z_lo, z_hi),
    )
    return img, u_min, u_max, v_min, v_max


def _rasterize_depth_rgb(
    u_f: np.ndarray,
    v_f: np.ndarray,
    w_f: np.ndarray,
    c_f: np.ndarray | None,
    u_min: float,
    v_min: float,
    cell_size: float,
    n_cols: int,
    n_rows: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Single-pass depth-buffer rasterization: per pixel, keep the max-w point
    and its colour (mid-grey if ``c_f`` is None). Returns (depth, rgb) 2D
    buffers, empty pixels at depth -inf. Shared by generate_surface's
    single-buffer and per-cloud paths.

    Replaces a prior two-pass implementation (an `np.maximum.at` scatter for
    the depth buffer, then a second full re-scan to find the winner mask and
    copy colour) with one vectorised sort: group points by pixel (`flat_idx`
    ascending) with the frontmost (highest w) point first in each group
    (`-w_f` ascending, i.e. w_f descending -- `np.lexsort`'s LAST key is
    primary), then take each group's first entry via an adjacent-diff. This
    avoids `np.maximum.at`, a slow unbuffered scatter-reduce, entirely.
    `u_f`/`v_f`/`w_f`/`c_f` are the already RAM-bounded-chunked, in-slab
    *retained* points from `_project_filter` (chunking there bounds only the
    transient projection step, not this final array) -- sorting them here in
    one shot, not per-chunk-then-merge, is what keeps this chunk-size
    invariant (see test_chunked_pipeline_matches_single_pass).

    Tie-break note: on an exact-w tie between two points landing in the same
    pixel, this keeps whichever sorts first in `order` (stable sort, so the
    lower-index point of the tied pair) -- the old two-pass version kept
    whichever appeared *last* in `w_f`. No caller relies on tie-break
    direction; noted here so it doesn't read as a bug later.
    """
    if _rust is not None and 0 < len(u_f) < 0xFFFF_FFFF:
        return _rasterize_depth_rgb_rust(
            u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows)
    return _rasterize_depth_rgb_numpy(
        u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows)


def _rasterize_depth_rgb_rust(u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows):
    """`_rasterize_depth_rgb_numpy` on the native core: one parallel
    atomic-max pass per pixel instead of a global lexsort (no per-point
    sort arrays, all cores). Same winner on ties (lower index)."""
    f32 = lambda a: np.ascontiguousarray(a, dtype=np.float32)  # noqa: E731
    c = None if c_f is None else np.ascontiguousarray(c_f, dtype=np.uint8)
    depth, rgb = _rust.rasterize_depth_rgb(
        f32(u_f), f32(v_f), f32(w_f), c,
        float(u_min), float(v_min), float(cell_size), n_cols, n_rows, _rust_threads,
    )
    return depth.reshape(n_rows, n_cols), rgb.reshape(n_rows, n_cols, 3)


def _rasterize_depth_rgb_numpy(u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows):
    """The numpy reference for `_rasterize_depth_rgb` (see its docstring) --
    `_rasterize_depth_rgb_rust` must match it bit for bit."""
    n_pix = n_rows * n_cols
    depth = np.full(n_pix, -np.inf, dtype=np.float32)
    pix_rgb = np.zeros((n_pix, 3), dtype=np.uint8)
    if len(u_f) == 0:
        return depth.reshape(n_rows, n_cols), pix_rgb.reshape(n_rows, n_cols, 3)

    col_idx, row_idx = _project_to_pixels(
        u_f, v_f, u_min, v_min, cell_size, n_cols, n_rows,
    )
    flat_idx = row_idx.astype(np.int64) * n_cols + col_idx

    order = np.lexsort((-w_f, flat_idx))
    sorted_flat = flat_idx[order]
    first = np.empty(len(sorted_flat), dtype=bool)
    first[0] = True
    first[1:] = sorted_flat[1:] != sorted_flat[:-1]

    winners = order[first]
    win_flat = sorted_flat[first]

    depth[win_flat] = w_f[winners]
    if c_f is not None:
        pix_rgb[win_flat] = c_f[winners]
    else:
        pix_rgb[win_flat] = 128   # mid-grey when the cloud has no RGB

    return depth.reshape(n_rows, n_cols), pix_rgb.reshape(n_rows, n_cols, 3)


# Default enlarge footprint (pixels) for a surface-mode cloud with no explicit
# override -- used both for the per-cloud table's "unmentioned cloud" fallback
# and the whole-render "no overrides at all" fast path in generate_surface.
# Raised from 1 (true native single-pixel) to 2 in v0.16.0: native size read
# as faintly see-through too often in practice (grazing angles, sensor noise).
# An explicit non-default `point_size` (the legacy uniform-override scalar) or
# a `cloud_point_sizes` entry for a specific cloud both still override this.
_DEFAULT_SURFACE_POINT_SIZE = 2

_CIRCLE_THRESHOLD = 2  # half-widths above this use a disk kernel instead of a
                        # square one -- softens the blocky/"mushy" look of
                        # large dilations without shrinking their effective
                        # coverage radius. Small/common sizes stay square.


def _dilate_points(
    pix_depth: np.ndarray, pix_rgb: np.ndarray, point_size: int
) -> tuple[np.ndarray, np.ndarray]:
    """Grow each rendered point's footprint by (point_size - 1) pixels per
    side (a `(2*point_size-1)²` square, or a disk above `_CIRCLE_THRESHOLD`),
    depth-arbitrated: a target pixel is overwritten only when the growing
    point's w (depth) is greater than whatever already occupies it, so a far
    point can never smear over a nearer surface.

    **Depth-awareness is load-bearing, not a nice-to-have (restored v0.18.2
    after a real regression)**: v0.18.0 briefly made this a simple,
    order-based "last write wins" growth (no depth check), reasoning that it
    was an acceptable simplification now that interior hole-fill was also
    removed. That was wrong. A facade's *exterior* wall commonly has
    coverage gaps (grazing angles, occlusion, normal scan incompleteness);
    the *interior* of the same building is usually scanned more completely.
    Without a depth check, growing points near a gap let whichever point's
    growth was processed last in the loop win that gap pixel regardless of
    which side of the wall it was on -- so interior points frequently won
    gap pixels over the (correct, nearer) exterior ones, and increasing
    `point_size` only spread the wrong colour further, since it grows every
    point uniformly with no way to prefer the nearer one. Symptoms reported:
    a facade reading as see-through straight through to interior rooms even
    at `point_size=6`, plus large blocky colour bleed at cloud silhouette
    edges (many adjacent order-dependent pixels compounding along a dense
    edge). This is exactly the failure mode `_depth_aware_splat` (this
    function's pre-v0.18.0 name/behaviour) was originally built to prevent,
    and is also why CloudCompare's own "increase point size until solid"
    trick works: its point-sprite rendering is GPU depth-tested, so an
    enlarged near point still correctly occludes a far one at the same
    screen pixel -- the same property this function restores.

    `point_size=1` is a no-op. Still writes the depth buffer: it remains
    load-bearing for `generate_surface`'s cross-cloud merge
    (`take = depth_i > pix_depth`) and the final white-vs-filled compose
    mask, in addition to this function's own intra-cloud depth arbitration.
    """
    if _rust is not None and point_size > 1:
        return _dilate_points_rust(pix_depth, pix_rgb, point_size)
    return _dilate_points_numpy(pix_depth, pix_rgb, point_size)


def _dilate_points_rust(
    pix_depth: np.ndarray, pix_rgb: np.ndarray, point_size: int
) -> tuple[np.ndarray, np.ndarray]:
    """`_dilate_points_numpy` on the native core: per-pixel ordered fold
    over the same offsets, row-parallel, no per-offset temporaries."""
    n_rows, n_cols = pix_depth.shape
    half = max(0, point_size - 1)
    d, c = _rust.dilate_points(
        np.ascontiguousarray(pix_depth, dtype=np.float32).reshape(-1),
        np.ascontiguousarray(pix_rgb, dtype=np.uint8).reshape(-1),
        n_rows, n_cols, half, half > _CIRCLE_THRESHOLD, _rust_threads,
    )
    return d.reshape(n_rows, n_cols), c.reshape(n_rows, n_cols, 3)


def _dilate_points_numpy(
    pix_depth: np.ndarray, pix_rgb: np.ndarray, point_size: int
) -> tuple[np.ndarray, np.ndarray]:
    """The numpy reference for `_dilate_points` (see its docstring) --
    `_dilate_points_rust` must match it bit for bit."""
    out_d = pix_depth.copy()
    out_c = pix_rgb.copy()
    half = max(0, point_size - 1)
    if half == 0:
        return out_d, out_c
    circular = half > _CIRCLE_THRESHOLD
    r2 = half * half
    n_rows, n_cols = pix_depth.shape
    for dr in range(-half, half + 1):
        for dc in range(-half, half + 1):
            if dr == 0 and dc == 0:
                continue
            if circular and dr * dr + dc * dc > r2:
                continue
            tr0, tr1 = max(0, dr), n_rows + min(0, dr)
            tc0, tc1 = max(0, dc), n_cols + min(0, dc)
            sr0, sr1 = max(0, -dr), n_rows + min(0, -dr)
            sc0, sc1 = max(0, -dc), n_cols + min(0, -dc)
            src_d = pix_depth[sr0:sr1, sc0:sc1]
            tgt_d = out_d[tr0:tr1, tc0:tc1]
            take = src_d > tgt_d
            tgt_d[take] = src_d[take]
            out_c[tr0:tr1, tc0:tc1][take] = pix_rgb[sr0:sr1, sc0:sc1][take]
    return out_d, out_c


def generate_surface(
    points: np.ndarray,
    colors: np.ndarray | None,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    cell_size: float,
    w_min: float,
    w_max: float,
    point_size: int = 1,
    padding_m: float = 0.0,
    clip_percentile: float = 0.001,
    auto_cell: bool = False,
    source: np.ndarray | None = None,
    point_size_overrides: dict[int, int] | None = None,
    transparent: bool = False,
    dark_background: bool = False,
) -> tuple[Image.Image, float, float, float, float, float]:
    """
    Depth-buffer surface render: per pixel, keep the point with the highest w
    (outward normal = closest to the scanner / camera side).

    No interior hole-fill (removed v0.18.0): a coverage gap (grazing angle,
    sparse cloud) now renders as a visible white pinhole rather than being
    automatically closed. `cell_size` (coarser grid, fewer/larger pixels) and
    `point_size`/`point_size_overrides` (bigger per-point footprint, see
    below) are the two levers to compensate manually.

    Args:
        points     : (N, 3) float64 point cloud
        colors     : (N, 3) uint8 RGB, or None → mid-grey fallback
        origin/u_hat/v_hat/n_hat : plane geometry (same as generate_xray)
        cell_size  : pixel size in metres (treated as the *minimum* when auto_cell)
        w_min/w_max: slab extent in n_hat direction
        point_size : square footprint per point in pixels. `1` is the
                     *sentinel* default: every point renders at
                     `_DEFAULT_SURFACE_POINT_SIZE` (2px, v0.16.0 -- was true
                     native 1px single-pixel before; native size read as
                     faintly see-through too often in practice, e.g. grazing
                     angles). Only a manual, explicit non-`1` value here is a
                     *uniform* legacy/whole-render override, bypassing
                     per-cloud handling entirely (see `point_size_overrides`
                     for the normal, per-cloud way to adjust one specific
                     cloud without opting out of the sentinel behavior).
        auto_cell  : if True, coarsen cell_size to the in-slab point density so
                     sparse clouds (e.g. photogrammetry roofs) fill in; never goes
                     finer than the given cell_size
        source     : optional (N,) per-point source-cloud id, aligned with
                     `points`. Used only to route a `point_size_overrides`
                     entry to the right cloud's points (see there) -- with no
                     overrides given, every point renders uniformly at
                     `point_size` (or the sentinel's default splat size)
                     regardless of `source`.

                     There used to be a second, automatic mechanism here: each
                     source cloud got its own density-derived splat size
                     (comparing its own ideal cell size to the shared grid's),
                     meant to make a sparse photogrammetry cloud read as solid
                     when merged with a denser lidar cloud. This was removed
                     (see git history) -- it made *why* one cloud's points
                     were bigger than another's opaque and unpredictable, and
                     for genuinely large density mismatches it still couldn't
                     guarantee solidity anyway. Whether a specific cloud needs
                     a bigger footprint is now entirely the caller's call, via
                     `point_size_overrides` -- predictable and visible instead
                     of a heuristic guess.
        point_size_overrides : optional {cloud_id: pixels} -- a manual nudge
                     for one or more specific clouds (by the same integer id
                     as `source`), e.g. when a cloud is too sparse for a
                     specific facade and needs a bigger footprint than the
                     `_DEFAULT_SURFACE_POINT_SIZE` default. Every other
                     (unmentioned) cloud keeps rendering at that default. Only
                     consulted when `point_size` is left at its sentinel
                     default of `1`; an explicit non-`1` `point_size` bypasses
                     this entirely. The per-point footprint growth itself
                     (`_dilate_points`) is depth-aware -- see its docstring.
        transparent : if True, output mode='RGBA' -- alpha=0 wherever a pixel
                     has no point (the same mask that would otherwise paint
                     it a solid fallback colour), alpha=255 elsewhere. There
                     is no blending at the empty/filled boundary
                     (`_dilate_points`/the compose step below are a hard
                     per-pixel choice, not a soft compositing result), so
                     this is a lossless conversion, not an approximation --
                     a coverage gap still shows as a hard-edged transparent
                     pinhole, just like it's a hard-edged opaque pinhole
                     today.
        dark_background: only affects the opaque case's empty-pixel fallback
                     colour -- black (0) instead of white (255) -- so a
                     coverage gap reads correctly against a dark canvas.
                     Real captured point colours are never altered by this
                     (a photo's colour is correct on either background);
                     transparent mode is unaffected entirely, since an empty
                     pixel there is alpha=0 either way.

    Returns:
        img        : PIL Image, mode='RGB' (opaque, white or black
                     background per `dark_background`) or 'RGBA'
                     (transparent) if `transparent`
        u_min, u_max, v_min, v_max : image extents in metres
        cell_size  : the effective pixel size used (may be coarser if auto_cell)
    """
    # Chunked project + slab filter (RAM-bounded, see _project_filter)
    u_f, v_f, w_f, c_f, src_f = _project_filter(
        points, colors, origin, u_hat, v_hat, n_hat, w_min, w_max, source=source
    )

    if len(u_f) == 0:
        raise ValueError(
            f"No points found in slab (w_min={w_min:.3f}, w_max={w_max:.3f}). "
            "Check slab_depth and section placement."
        )

    if auto_cell:
        cell_size = _auto_cell_size(u_f, v_f, cell_size)

    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    distinct = np.unique(src_f) if src_f is not None else np.empty(0)

    if point_size == 1:
        if point_size_overrides and src_f is not None:
            # At least one cloud has a manual override: rasterize + dilate
            # each source cloud independently at its own size (the default
            # size, unless overridden), then merge -- this cross-cloud merge
            # stays depth-aware (whichever cloud is frontmost per pixel
            # wins), even though the intra-cloud dilation itself is not.
            pix_depth = np.full((n_rows, n_cols), -np.inf, dtype=np.float32)
            pix_rgb = np.zeros((n_rows, n_cols, 3), dtype=np.uint8)
            for cid in distinct:
                m = src_f == cid
                u_i, v_i, w_i = u_f[m], v_f[m], w_f[m]
                c_i = c_f[m] if c_f is not None else None
                size_i = point_size_overrides.get(int(cid), _DEFAULT_SURFACE_POINT_SIZE)
                depth_i, rgb_i = _rasterize_depth_rgb(
                    u_i, v_i, w_i, c_i, u_min, v_min, cell_size, n_cols, n_rows
                )
                depth_i, rgb_i = _dilate_points(depth_i, rgb_i, size_i)
                take = depth_i > pix_depth
                pix_depth[take] = depth_i[take]
                pix_rgb[take] = rgb_i[take]
        else:
            # No overrides: every point renders uniformly at the default
            # size, in one pass -- no per-cloud masking/looping needed.
            pix_depth, pix_rgb = _rasterize_depth_rgb(
                u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows
            )
            pix_depth, pix_rgb = _dilate_points(
                pix_depth, pix_rgb, _DEFAULT_SURFACE_POINT_SIZE
            )
    else:
        pix_depth, pix_rgb = _rasterize_depth_rgb(
            u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows
        )
        pix_depth, pix_rgb = _dilate_points(pix_depth, pix_rgb, point_size)

    img = _compose_surface_image(pix_depth, pix_rgb, transparent, dark_background)
    return img, u_min, u_max, v_min, v_max, cell_size


def _compose_surface_image(
    pix_depth: np.ndarray,
    pix_rgb: np.ndarray,
    transparent: bool,
    dark_background: bool,
) -> Image.Image:
    """Final compose + vertical flip shared by `generate_surface` and
    `generate_surface_streaming`: paint the paper/transparent fallback where
    `pix_depth` is still `-inf` (never hit by a point), then flip so row 0
    is the top of the image (max v). See `generate_surface`'s docstring for
    `transparent`/`dark_background` semantics."""
    has_point = pix_depth > -np.inf

    if transparent:
        # Alpha=0 where still empty instead of painting it white -- a hard
        # mask, same as the RGB compose below, just carried as opacity
        # instead of baked into the color (see generate_surface's docstring).
        alpha = np.where(has_point, np.uint8(255), np.uint8(0))
        buf = np.dstack([pix_rgb, alpha])
        mode = "RGBA"
    else:
        # Compose: paper colour where still empty (no interior hole-fill,
        # v0.18.0 -- a coverage gap now stays a visible pinhole; see
        # generate_surface's docstring). White for light background, black
        # for dark.
        paper = np.uint8(0) if dark_background else np.uint8(255)
        buf = np.where(has_point[:, :, None], pix_rgb, paper)
        mode = "RGB"

    # Flip vertically: row 0 = top of image = max v
    img_data = np.flipud(buf)
    return Image.fromarray(img_data.astype(np.uint8), mode=mode)


def generate_surface_streaming(
    load_xyz_fn,
    load_xyzrgb_fn,
    units: list,
    unit_cloud_id: list[int],
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    cell_size: float,
    w_min: float,
    w_max: float,
    point_size: int = 1,
    padding_m: float = 0.0,
    clip_percentile: float = 0.001,
    auto_cell: bool = False,
    point_size_overrides: dict[int, int] | None = None,
    cut_half_width: float | None = None,
    transparent: bool = False,
    dark_background: bool = False,
    progress_cb=None,
) -> tuple[Image.Image, float, float, float, float, float, np.ndarray | None]:
    """Full-resolution streaming equivalent of `generate_surface`, for a
    cloud too large to hold resident in RAM. Two passes, like
    `generate_xray_streaming` (see its docstring for the shared design:
    exact histogram bounds, required verbatim `w_min`/`w_max`, real plane
    `origin`, folded-in cut overlay) -- but unlike xray streaming, this is
    exactly bit-identical to the in-memory `generate_surface` (mod the same
    histogram-bounds approximation), not just equivalent in spirit, because
    of one hard invariant:

    **NEVER dilate inside the per-unit loop.** `_dilate_points` needs every
    point within `point_size` pixels of a given pixel present in the SAME
    call -- an E57 streaming chunk cuts through space arbitrarily, so
    dilating one chunk's rasterized result before merging it with the next
    would leave visible seams at chunk boundaries with no exception raised
    to catch it. Instead, pass 2 accumulates a RAW (undilated) per-pixel
    depth/rgb buffer across every unit via the same associative max-merge
    `generate_surface`'s own per-cloud branch already uses
    (`take = depth_i > pix_depth`) -- just applied across chunks instead of
    across clouds -- and dilation happens exactly ONCE, after the last unit
    has contributed.

    `load_xyz_fn`/`load_xyzrgb_fn` are two loaders for the same `units`
    (both `cli.CloudUnitReader` methods on one shared reader instance):
    pass 1 uses the cheaper xyz-only `load_xyz_fn` (bounds/density don't
    need colour), pass 2 uses `load_xyzrgb_fn`. `unit_cloud_id[i]` is the
    job-local source-cloud id of `units[i]` (see
    `cli._stream_units_by_cloud`), used only to route points into the right
    group when `point_size_overrides` is given (see grouping below) --
    ignored otherwise.

    **REQUIRED when grouping is active: `unit_cloud_id` must be grouped
    contiguously per cloud** (every unit of cloud 0, then every unit of
    cloud 1, ...) -- `cli._stream_units_by_cloud` guarantees this by
    construction. Only ONE group's raw accumulator is ever held resident;
    pass 2 flushes (dilates + merges into the final result) as soon as the
    id changes, instead of keeping every group's buffer alive until the
    end. This is load-bearing for memory, not just an implementation
    detail: a project with many `[[clouds]]` entries and per-cloud
    `cloud_point_sizes` overrides (see `gui.CloudRow`'s docstring) could
    naively keep one resident buffer pair per distinct id -- tens of GB for
    a project with dozens of clouds -- the same OOM class this whole
    streaming effort exists to prevent. A non-contiguous id (the same
    id reappearing after another id was seen) raises `ValueError` rather
    than silently producing wrong output.

    Grouping mirrors `generate_surface`'s branching exactly:
      - `point_size == 1` and no `point_size_overrides`: ONE combined raw
        buffer regardless of source cloud (cross-cloud gap-filling at the
        default size -- matches `generate_surface`'s "no overrides" fast
        path).
      - `point_size == 1` and `point_size_overrides` given: one raw buffer
        PER DISTINCT `unit_cloud_id`, each dilated at its own
        override-or-default size, then cross-merged by depth.
      - explicit `point_size != 1`: one combined buffer, dilated once at
        that size (matches the sentinel-bypass branch).

    Plan regions are NOT supported (surface mode never supports them, in
    memory or streamed) -- there is no `regions` parameter at all; the
    caller is responsible for warning and simply not routing a
    regioned plan here.

    Returns `(img, u_min, u_max, v_min, v_max, cell_size, cut_pixels)` --
    `cell_size` is echoed back (may be coarsened by `auto_cell`);
    `cut_pixels` is `None` unless `cut_half_width` was given (ready for
    `_paint_cut_pixels`).

    Same forward-only-reader contract as `generate_xray_streaming`: every
    unit must be read exactly once per pass, in order, with no skipping
    (see `cli.CloudUnitReader`'s docstring).
    """
    if not units:
        raise ValueError("No cloud units to render.")
    ou = float(origin @ u_hat)
    ov = float(origin @ v_hat)
    ow = float(origin @ n_hat)
    n_units = len(units)

    # --- Pass 1: exact bounds + density (xyz only, no colour needed yet) ---
    u_hist: dict[int, int] = {}
    v_hist: dict[int, int] = {}
    u_min_exact = u_max_exact = v_min_exact = v_max_exact = None
    total_n = 0
    for i, unit in enumerate(units):
        if progress_cb:
            progress_cb(i, 2 * n_units)
        pts = load_xyz_fn(unit)
        u = pts @ u_hat; u -= ou
        v = pts @ v_hat; v -= ov
        w = pts @ n_hat; w -= ow
        del pts
        slab_mask, _, _, _ = _stream_point_masks(u, v, w, w_min, w_max, None, None)
        u_s = u[slab_mask]
        v_s = v[slab_mask]
        del u, v, w, slab_mask
        if len(u_s):
            _update_axis_hist(u_hist, u_s, _TRIM_BIN_M)
            _update_axis_hist(v_hist, v_s, _TRIM_BIN_M)
            fu_min, fu_max = float(u_s.min()), float(u_s.max())
            fv_min, fv_max = float(v_s.min()), float(v_s.max())
            u_min_exact = fu_min if u_min_exact is None else min(u_min_exact, fu_min)
            u_max_exact = fu_max if u_max_exact is None else max(u_max_exact, fu_max)
            v_min_exact = fv_min if v_min_exact is None else min(v_min_exact, fv_min)
            v_max_exact = fv_max if v_max_exact is None else max(v_max_exact, fv_max)
            total_n += len(u_s)
        del u_s, v_s

    if total_n == 0:
        raise ValueError(
            f"No points found in slab (w_min={w_min:.3f}, w_max={w_max:.3f}). "
            "Check slab_depth and section placement."
        )

    if auto_cell:
        cell_size = _auto_cell_size_from_stats(
            total_n, u_max_exact - u_min_exact, v_max_exact - v_min_exact, cell_size,
        )

    u_min, u_max, v_min, v_max, n_cols, n_rows, cell_size = _grid_bounds_from_hist(
        u_hist, v_hist, u_min_exact, u_max_exact, v_min_exact, v_max_exact,
        total_n, cell_size, clip_percentile, padding_m,
    )
    del u_hist, v_hist

    # --- Pass 2: re-stream, rasterize + raw-merge per group, cut overlay ---
    # `grouped` decides which of generate_surface's three branches this
    # matches -- see the grouping note in the docstring above.
    #
    # Only ONE group's raw accumulator is ever resident at a time: since
    # `cli._stream_units_by_cloud` emits `units` grouped contiguously by
    # cloud (every unit of cloud 0, then every unit of cloud 1, ...), pass 2
    # can flush (dilate + merge into the final pix_depth/pix_rgb) as soon as
    # `unit_cloud_id` changes, instead of keeping every group's buffer
    # resident until the end. Getting this wrong is a real OOM regression in
    # the feature meant to prevent one: a project with many `[[clouds]]`
    # entries and per-cloud `cloud_point_sizes` overrides (see gui.py's
    # CloudRow docstring) could otherwise hold one resident buffer pair per
    # cloud (tens of GB for a project with dozens of clouds) for one
    # point-size nudge. Peak here is 2 buffer pairs (the current
    # group's raw accumulator + the running final result), same as
    # `generate_surface`'s own per-cloud loop.
    grouped = point_size == 1 and bool(point_size_overrides)
    pix_depth = np.full((n_rows, n_cols), -np.inf, dtype=np.float32)
    pix_rgb = np.zeros((n_rows, n_cols, 3), dtype=np.uint8)
    cur_gid: int | None = None
    cur_depth: np.ndarray | None = None
    cur_rgb: np.ndarray | None = None
    # Native core: one persistent per-group depth buffer fed chunk by chunk
    # (same winner rules as the numpy `take = depth_i > cur_depth` merge),
    # instead of a full-grid rasterize + merge per chunk.
    cur_acc = None
    seen_gids: set[int] = set()

    def _flush_group():
        nonlocal cur_depth, cur_rgb, cur_acc
        if cur_acc is not None:
            d, c = cur_acc.finish()
            cur_depth, cur_rgb = d.reshape(n_rows, n_cols), c.reshape(n_rows, n_cols, 3)
            cur_acc = None
        if cur_depth is None:
            return
        if grouped:
            size = point_size_overrides.get(cur_gid, _DEFAULT_SURFACE_POINT_SIZE)
        else:
            size = _DEFAULT_SURFACE_POINT_SIZE if point_size == 1 else point_size
        depth_i, rgb_i = _dilate_points(cur_depth, cur_rgb, size)   # only dilate here
        take = depth_i > pix_depth
        pix_depth[take] = depth_i[take]
        pix_rgb[take] = rgb_i[take]
        cur_depth = cur_rgb = None

    cut_parts: list[np.ndarray] | None = [] if cut_half_width is not None else None

    def _merge_cut():
        nonlocal cut_parts
        if cut_parts is not None and len(cut_parts) > 1:
            cut_parts = [np.unique(np.concatenate(cut_parts))]

    for i, unit in enumerate(units):
        if progress_cb:
            progress_cb(n_units + i, 2 * n_units)
        gid = unit_cloud_id[i] if grouped else 0
        if gid != cur_gid:
            _flush_group()
            if gid in seen_gids:
                raise ValueError(
                    "generate_surface_streaming requires unit_cloud_id "
                    "grouped contiguously per cloud (see "
                    "cli._stream_units_by_cloud) -- a non-contiguous group "
                    f"id {gid} reappeared after being flushed"
                )
            seen_gids.add(gid)
            cur_gid = gid
            if _rust is not None:
                cur_acc = _rust.DepthAccumulator(n_cols, n_rows, _rust_threads)
            else:
                cur_depth = np.full((n_rows, n_cols), -np.inf, dtype=np.float32)
                cur_rgb = np.zeros((n_rows, n_cols, 3), dtype=np.uint8)

        xyz, rgb = load_xyzrgb_fn(unit)
        u = xyz @ u_hat; u -= ou
        v = xyz @ v_hat; v -= ov
        w = xyz @ n_hat; w -= ow
        del xyz
        slab_mask, _, _, cut_mask = _stream_point_masks(
            u, v, w, w_min, w_max, None, cut_half_width,
        )
        if cut_parts is not None:
            _accumulate_cut_pixels(
                cut_parts, u, v, cut_mask, u_min, v_min, cell_size, n_cols, n_rows,
            )
        # float32, matching `_project_filter`'s contract for the in-memory
        # path (plane-relative distances are metres-scale, so float32 error
        # is negligible) -- required for streaming/in-memory bit-identical
        # equivalence, not just an optimization.
        u_s = u[slab_mask].astype(np.float32)
        v_s = v[slab_mask].astype(np.float32)
        w_s = w[slab_mask].astype(np.float32)
        c_s = rgb[slab_mask] if rgb is not None else None
        del u, v, w, slab_mask, cut_mask, rgb

        # NEVER dilate here -- accumulate raw depth/rgb only (see the hard
        # invariant in this function's docstring).
        chunk = _chunk_pts()
        for s in range(0, len(u_s) if cur_acc is not None else 0, chunk):
            cur_acc.add_chunk(
                u_s[s:s + chunk], v_s[s:s + chunk], w_s[s:s + chunk],
                np.ascontiguousarray(c_s[s:s + chunk], dtype=np.uint8)
                if c_s is not None else None,
                float(u_min), float(v_min), float(cell_size),
            )
        for s in range(0, len(u_s) if cur_acc is None else 0, chunk):
            depth_i, rgb_i = _rasterize_depth_rgb(
                u_s[s:s + chunk], v_s[s:s + chunk], w_s[s:s + chunk],
                c_s[s:s + chunk] if c_s is not None else None,
                u_min, v_min, cell_size, n_cols, n_rows,
            )
            take = depth_i > cur_depth
            cur_depth[take] = depth_i[take]
            cur_rgb[take] = rgb_i[take]
        del u_s, v_s, w_s, c_s

        if cut_parts is not None and (i + 1) % _STREAM_MERGE_EVERY == 0:
            _merge_cut()
    _flush_group()
    _merge_cut()

    img = _compose_surface_image(pix_depth, pix_rgb, transparent, dark_background)

    cut_pixels = None
    if cut_parts is not None:
        cut_pixels = cut_parts[0] if cut_parts else np.empty(0, dtype=np.int64)

    if progress_cb:
        progress_cb(2 * n_units, 2 * n_units)
    return img, u_min, u_max, v_min, v_max, cell_size, cut_pixels


def overlay_section_cut(
    img: Image.Image,
    points: np.ndarray,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
    u_min: float,
    v_min: float,
    cell_size: float,
    cut_half_width: float = 0.05,
    point_size: int = 3,
    dark_background: bool = False,
) -> Image.Image:
    """Overlay thick marks at points within cut_half_width of the section plane.

    Creates a bold section-cut line effect for architectural cut sections.
    The mark uses the same `ink` colour the base image was rendered with
    (`dark_background`: black for light background, white for dark) --
    independent of `img.mode`, since a transparent render's own ink is no
    longer always white (see `generate_xray`'s `dark_background` param).
    """
    # Only points within cut_half_width of the plane are kept (chunked filter).
    u_c, v_c, _, _, _ = _project_filter(
        points, None, origin, u_hat, v_hat, n_hat,
        -cut_half_width, +cut_half_width,
    )
    if len(u_c) == 0:
        return img

    n_cols, n_rows = img.width, img.height
    col_idx = np.clip(((u_c - u_min) / cell_size).astype(np.int32), 0, n_cols - 1)
    row_idx = np.clip(((v_c - v_min) / cell_size).astype(np.int32), 0, n_rows - 1)
    row_flip = (n_rows - 1) - row_idx

    # Deduplicate pixels before expanding to kernel
    flat = row_flip.astype(np.int64) * n_cols + col_idx.astype(np.int64)
    unique_flat = np.unique(flat)
    return _paint_cut_pixels(img, unique_flat, n_cols, point_size, dark_background)


def _paint_cut_pixels(
    img: Image.Image,
    unique_flat: np.ndarray | None,
    n_cols: int,
    point_size: int,
    dark_background: bool,
) -> Image.Image:
    """Shared tail of `overlay_section_cut`: paint thick marks at pixel ids
    already computed as row-flipped, image-space `row*n_cols+col` indices
    (see `overlay_section_cut` and `generate_xray_streaming`'s
    `cut_half_width` path, which both produce `unique_flat` the same way).
    A no-op if `unique_flat` is `None` or empty."""
    if unique_flat is None or len(unique_flat) == 0:
        return img
    n_rows = img.height
    uf_row = (unique_flat // n_cols).astype(np.int32)
    uf_col = (unique_flat % n_cols).astype(np.int32)

    arr = np.array(img)
    # ink+opaque, ink chosen by dark_background (see overlay_section_cut's
    # docstring) -- NOT by img.mode, since a transparent image's own ink can
    # be either colour. Alpha (where the mode carries one) is always forced
    # to fully opaque, same as before.
    ink = np.uint8(255) if dark_background else np.uint8(0)
    mark = {
        "L":    ink,
        "LA":   np.array([ink, 255], dtype=np.uint8),
        "RGB":  np.full(3, ink, dtype=np.uint8),
        "RGBA": np.array([ink, ink, ink, 255], dtype=np.uint8),
    }[img.mode]
    half = point_size // 2
    for dr in range(-half, half + 1):
        for dc in range(-half, half + 1):
            r = np.clip(uf_row + dr, 0, n_rows - 1)
            c = np.clip(uf_col + dc, 0, n_cols - 1)
            arr[r, c] = mark
    return Image.fromarray(arr, img.mode)
