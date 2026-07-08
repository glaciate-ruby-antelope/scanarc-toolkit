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

import numpy as np
from PIL import Image


_MARGIN_FRAC = 0.10  # proportional margin added to EACH side of the image
_MAX_GRID_CELLS = 400_000_000  # guard against pathologically large grids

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


def _compute_grid_bounds(
    u_f: np.ndarray,
    v_f: np.ndarray,
    cell_size: float,
    clip_percentile: float,
    padding_m: float,
) -> tuple[float, float, float, float, int, int]:
    """Image bounds + pixel grid size for a set of in-slab (u, v) points.

    Tight extent (optionally outlier-clipped) is expanded by a proportional
    margin (``_MARGIN_FRAC`` of each axis extent, per side) plus any extra
    absolute ``padding_m``.  Returns (u_min, u_max, v_min, v_max, n_cols, n_rows).
    """
    if clip_percentile > 0.0 and len(u_f) > 100:
        u_min = float(np.percentile(u_f, clip_percentile * 100))
        u_max = float(np.percentile(u_f, (1.0 - clip_percentile) * 100))
        v_min = float(np.percentile(v_f, clip_percentile * 100))
        v_max = float(np.percentile(v_f, (1.0 - clip_percentile) * 100))
    else:
        u_min = float(u_f.min())
        u_max = float(u_f.max())
        v_min = float(v_f.min())
        v_max = float(v_f.max())

    margin_u = _MARGIN_FRAC * (u_max - u_min) + padding_m
    margin_v = _MARGIN_FRAC * (v_max - v_min) + padding_m
    u_min -= margin_u
    u_max += margin_u
    v_min -= margin_v
    v_max += margin_v

    n_cols = max(1, int(np.ceil((u_max - u_min) / cell_size)))
    n_rows = max(1, int(np.ceil((v_max - v_min) / cell_size)))
    if n_cols * n_rows > _MAX_GRID_CELLS:
        raise ValueError(
            f"Grid too large: {n_cols} x {n_rows} = {n_cols*n_rows:,} cells. "
            "Increase cell_size or reduce slab extent."
        )
    return u_min, u_max, v_min, v_max, n_cols, n_rows


def _auto_cell_size(
    u_f: np.ndarray,
    v_f: np.ndarray,
    base_cell: float,
    target_pts_per_cell: float = 2.0,
    max_cell: float = 0.10,
) -> float:
    """Pick a pixel size from in-slab point density for surface renders.

    Sizes each pixel to hold ~``target_pts_per_cell`` points on average
    (``cell ≈ sqrt(target · area / N)``), so a sparse photogrammetry roof gets
    coarse pixels that the splat + hole-fill can connect into a solid surface,
    while a dense facade stays fine.  Clamped to ``[base_cell, max_cell]`` — it
    only ever *coarsens* relative to the configured ``base_cell``, so dense
    surfaces are never blurred below the project default.
    """
    n = len(u_f)
    du = float(u_f.max() - u_f.min())
    dv = float(v_f.max() - v_f.min())
    area = du * dv
    if n < 2 or area <= 0.0:
        return base_cell
    spacing = np.sqrt(target_pts_per_cell * area / n)
    return float(np.clip(spacing, base_cell, max_cell))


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
) -> tuple[Image.Image, float, float, float, float]:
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

    Returns:
        img           : PIL Image, mode='L', 8-bit greyscale
                        White = empty, dark = dense (like pencil on paper)
                        Row 0 = top of image = maximum v (up or north)
        u_min, u_max  : extent of the image in u direction (metres)
        v_min, v_max  : extent of the image in v direction (metres)

    Raises:
        ValueError if no points are found in the slab.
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
    u_min, u_max, v_min, v_max, n_cols, n_rows = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    # --- Vectorised voxel accumulation, chunked ---
    # Encode each point as a unique 3D voxel integer
    #   vox = (row * n_cols + col) * n_voxel_layers + layer
    # and deduplicate per chunk (each voxel counted at most once regardless of
    # point density); the final np.unique merges the per-chunk unique sets, so
    # the int64 index transients never span the whole filtered cloud.
    depth_range = w_max - w_min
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

    # --- Tone mapping ---
    # sqrt scale: moderate compression, preserves gradation better than log
    # for architectural sections (not as aggressive as point cloud terrain maps)
    acc_max = float(accumulation.max())
    if acc_max > 0:
        acc_norm = np.sqrt(accumulation / acc_max)
    else:
        acc_norm = accumulation

    # Invert: dense = dark (0), empty = white (255)
    # Flip vertically: row 0 = bottom in numpy but we want row 0 = top in image
    # so that v (height or northing) increases upward when displayed
    img_data = np.flipud(((1.0 - acc_norm) * 255).astype(np.uint8))

    img = Image.fromarray(img_data, mode="L")
    return img, u_min, u_max, v_min, v_max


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
    img, u_min, u_max, v_min, v_max = generate_xray(
        points, origin, u_hat, v_hat, n_hat, cell_size, z_min, z_max, n_voxel_layers
    )
    return img, u_min, u_max, v_min, v_max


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
    # Clip Z to 99.99th percentile to exclude outlier points (birds, scanner targets)
    # that would otherwise create large empty areas above the building. Passed as
    # a v_clip filter instead of copying the (multi-GB) cloud.
    z_lo = float(np.quantile(points[:, 2], 0.0001))
    z_hi = float(np.quantile(points[:, 2], 0.9999))
    img, u_min, u_max, v_min, v_max = generate_xray(
        points, origin, u_hat, v_hat, n_hat, cell_size, y_min, y_max,
        n_voxel_layers, v_clip=(z_lo, z_hi),
    )
    return img, u_min, u_max, v_min, v_max


def _shift2d(a: np.ndarray, dr: int, dc: int, fill) -> np.ndarray:
    """Return ``a`` shifted by (dr, dc) rows/cols; cells shifted in = ``fill``."""
    out = np.full_like(a, fill)
    n_rows, n_cols = a.shape[0], a.shape[1]
    tr0, tr1 = max(0, dr), n_rows + min(0, dr)
    tc0, tc1 = max(0, dc), n_cols + min(0, dc)
    sr0, sr1 = max(0, -dr), n_rows + min(0, -dr)
    sc0, sc1 = max(0, -dc), n_cols + min(0, -dc)
    out[tr0:tr1, tc0:tc1] = a[sr0:sr1, sc0:sc1]
    return out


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
    """Chunked depth-buffer rasterization: per pixel, keep the max-w point and
    its colour (mid-grey if ``c_f`` is None). Returns (depth, rgb) 2D buffers,
    empty pixels at depth -inf. Shared by generate_surface's single-buffer and
    per-cloud paths.
    """
    chunk = _chunk_pts()
    depth = np.full(n_rows * n_cols, -np.inf, dtype=np.float32)
    for s in range(0, len(u_f), chunk):
        col_idx, row_idx = _project_to_pixels(
            u_f[s:s + chunk], v_f[s:s + chunk],
            u_min, v_min, cell_size, n_cols, n_rows,
        )
        flat_idx = row_idx.astype(np.int64) * n_cols + col_idx
        np.maximum.at(depth, flat_idx, w_f[s:s + chunk])

    pix_rgb = np.zeros((n_rows * n_cols, 3), dtype=np.uint8)
    for s in range(0, len(u_f), chunk):
        col_idx, row_idx = _project_to_pixels(
            u_f[s:s + chunk], v_f[s:s + chunk],
            u_min, v_min, cell_size, n_cols, n_rows,
        )
        flat_idx = row_idx.astype(np.int64) * n_cols + col_idx
        winner = w_f[s:s + chunk] == depth[flat_idx]
        if c_f is not None:
            pix_rgb[flat_idx[winner]] = c_f[s:s + chunk][winner]
        else:
            pix_rgb[flat_idx[winner]] = 128   # mid-grey when the cloud has no RGB

    return depth.reshape(n_rows, n_cols), pix_rgb.reshape(n_rows, n_cols, 3)


# Default splat footprint (pixels) for a surface-mode cloud with no explicit
# override -- used both for the per-cloud table's "unmentioned cloud" fallback
# and the whole-render "no overrides at all" fast path in generate_surface.
# Raised from 1 (true native single-pixel) to 2 in v0.16.0: native size read
# as faintly see-through too often in practice (grazing angles, sensor noise)
# even with the resolution-aware interior hole-fill closing small gaps; 2px is
# still a small, square (not disk) footprint -- well under _CIRCLE_THRESHOLD
# below -- just enough to read as solid by default. An explicit non-default
# `point_size` (the legacy uniform-override scalar) or a `cloud_point_sizes`
# entry for a specific cloud both still override this per usual.
_DEFAULT_SURFACE_POINT_SIZE = 2

_CIRCLE_THRESHOLD = 2  # half-widths above this use a disk kernel instead of a
                        # square one -- softens the blocky/"mushy" look of large
                        # auto-derived splats (a sparse secondary cloud sharing a
                        # grid with a much denser one) without shrinking their
                        # effective coverage radius, so solidity is unaffected.
                        # Small/common splats (explicit point_size=2/3
                        # overrides) stay square, unchanged.


def _depth_aware_splat(
    pix_depth: np.ndarray, pix_rgb: np.ndarray, point_size: int
) -> tuple[np.ndarray, np.ndarray]:
    """Stamp each filled pixel over a (2*point_size-1)² footprint, depth-arbitrated.

    `point_size=1` is a no-op (the point's own native pixel, `half=0`); each
    increment beyond that grows the footprint by one ring per side
    (`half = point_size - 1`) -- every whole-pixel step visibly changes the
    render (a previous `half = point_size // 2` mapping wasted every other
    integer, e.g. 2 and 3 produced an identical footprint, which read as
    "big jumps" when nudging a per-cloud override).

    A target pixel is overwritten only when the splatting point's w (depth) is
    greater than whatever already occupies it, so a far point can never smear
    over a nearer surface — the failure mode of the old last-write square kernel,
    which produced horizontal streaks on sparse clouds.  The result is
    order-independent: each target keeps the colour of the frontmost source point
    in its footprint.  Above `_CIRCLE_THRESHOLD`, the footprint is a disk rather
    than a square (same radius, ~21% less area at the corners) to soften the
    blocky look of large splats.  Returns (depth, rgb) 2D buffers.
    """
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


_CLOSE_RADIUS_MM = 10.0  # target real-world gap width (mm) the closing pass
                          # should still classify as an interior hole rather than
                          # exterior background -- converted to a pixel radius
                          # per render (_close_radius_px) so it stays constant in
                          # real terms as cell_size changes, instead of silently
                          # shrinking on finer grids (see _close_radius_px).


def _close_radius_px(cell_size: float) -> int:
    """Closing radius in pixels, sized so 2*radius*cell_size stays close to
    `_CLOSE_RADIUS_MM` regardless of resolution.

    A real-world gap (grazing-angle coverage drop, sensor noise) has a fixed
    physical width in mm. A *fixed pixel* closing radius (the pre-v0.13.8
    behaviour, always 1 px) bridges a shrinking real-world distance as
    cell_size gets finer -- e.g. 1 px bridged 10 mm at the old 5 mm default
    but only 4 mm at 2 mm/px, so gaps that used to close (and render solid)
    started reading as exterior/see-through purely because the grid got
    finer, with no change to the actual scan coverage. Floored at 1 px, so
    already-coarse renders (e.g. a sparse photogrammetry roof auto-coarsened
    to ~18 mm/px) are completely unaffected -- this only ever grows the
    radius for finer-than-`_CLOSE_RADIUS_MM`-implied grids, never shrinks it
    below the old constant behaviour.
    """
    return max(1, round(_CLOSE_RADIUS_MM / 1000.0 / (2.0 * cell_size)))


def _dilate_bool(mask: np.ndarray, radius: int) -> np.ndarray:
    """OR of ``mask`` shifted by every offset within a ``radius`` square kernel."""
    out = mask.copy()
    for dr in range(-radius, radius + 1):
        for dc in range(-radius, radius + 1):
            if dr == 0 and dc == 0:
                continue
            out |= _shift2d(mask, dr, dc, False)
    return out


def _erode_bool(mask: np.ndarray, radius: int) -> np.ndarray:
    """AND of ``mask`` shifted by every offset within a ``radius`` square kernel."""
    out = mask.copy()
    for dr in range(-radius, radius + 1):
        for dc in range(-radius, radius + 1):
            if dr == 0 and dc == 0:
                continue
            out &= _shift2d(mask, dr, dc, True)
    return out


def _fill_interior_holes(out_d: np.ndarray, out_c: np.ndarray, close_radius: int = 1) -> None:
    """Fill enclosed empty pixels from the nearest filled pixel, in place.

    Empty pixels reachable from the image border are treated as exterior
    background and left white; only interior holes (pinholes inside the rendered
    surface) are filled.  Each hole pixel takes the colour of its nearest filled
    neighbour, preferring the one in front (highest w) on ties — a depth-aware
    grassfire.  Operates in place on out_d / out_c.
    """
    NEG = -np.inf
    n_rows, n_cols = out_d.shape
    empty = out_d == NEG
    if not empty.any():
        return

    # Morphological closing on the filled mask (dilate then erode by
    # close_radius, see _close_radius_px): points are rendered at their true,
    # un-inflated size (no splat floor -- see generate_surface's docstring),
    # so narrow, few-pixel gaps between them -- from grazing angles, sensor
    # noise, or simply normal point spacing -- are common and would otherwise
    # chain into a path reaching the image border and get misclassified as
    # exterior background instead of an interior hole, leaving the surface
    # see-through there. This is what keeps the render solid WITHOUT
    # enlarging any point: closing only affects which pixels the flood fill
    # below is allowed to travel through; it doesn't change which pixels
    # actually get filled (still the true `empty` mask), so a filled pixel
    # still shows the real frontmost point's colour, not a synthetically
    # dilated blob around it.
    filled_closed = _erode_bool(_dilate_bool(~empty, close_radius), close_radius)
    empty_for_flood = empty & ~filled_closed

    # Flood the exterior: empty pixels connected to the border (4-connectivity).
    exterior = np.zeros((n_rows, n_cols), dtype=bool)
    exterior[0, :] = exterior[-1, :] = True
    exterior[:, 0] = exterior[:, -1] = True
    exterior &= empty_for_flood
    max_iters = n_rows + n_cols
    for _ in range(max_iters):
        grown = exterior.copy()
        grown[1:, :]  |= exterior[:-1, :]
        grown[:-1, :] |= exterior[1:, :]
        grown[:, 1:]  |= exterior[:, :-1]
        grown[:, :-1] |= exterior[:, 1:]
        grown &= empty_for_flood
        if np.array_equal(grown, exterior):
            break
        exterior = grown

    work = empty & ~exterior        # interior holes only (the true empty mask)
    if not work.any():
        return

    offsets = [(-1, 0), (1, 0), (0, -1), (0, 1),
               (-1, -1), (-1, 1), (1, -1), (1, 1)]
    for _ in range(max_iters):
        if not work.any():
            break
        best_d = np.full((n_rows, n_cols), NEG)
        best_c = np.zeros((n_rows, n_cols, 3), dtype=np.uint8)
        for dr, dc in offsets:
            nd = _shift2d(out_d, dr, dc, NEG)
            cand = work & (nd > best_d)
            if cand.any():
                nc = _shift2d(out_c, dr, dc, 0)
                best_d[cand] = nd[cand]
                best_c[cand] = nc[cand]
        fill_now = work & (best_d > NEG)
        if not fill_now.any():
            break                   # remaining holes have no filled neighbour
        out_d[fill_now] = best_d[fill_now]
        out_c[fill_now] = best_c[fill_now]
        work &= ~fill_now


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
) -> tuple[Image.Image, float, float, float, float, float, dict[int, int]]:
    """
    Depth-buffer surface render: per pixel, keep the point with the highest w
    (outward normal = closest to the scanner / camera side).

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
                     this entirely. `_depth_aware_splat` switches to a
                     disk-shaped footprint above `_CIRCLE_THRESHOLD` (see
                     there) for a large override, to soften the blocky look
                     without shrinking its coverage radius.

    Returns:
        img        : PIL Image, mode='RGB', white background
        u_min, u_max, v_min, v_max : image extents in metres
        cell_size  : the effective pixel size used (may be coarser if auto_cell)
        auto_sizes : {cloud_id: _DEFAULT_SURFACE_POINT_SIZE} for every distinct
                     cloud present, when `point_size == 1` and `source` was
                     given -- i.e. what each cloud renders at absent an
                     override, for callers that want to show that as a hint.
                     Empty when `source` is None or `point_size != 1` (an
                     explicit uniform override bypassed per-cloud handling
                     entirely).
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

    u_min, u_max, v_min, v_max, n_cols, n_rows = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    distinct = np.unique(src_f) if src_f is not None else np.empty(0)

    if point_size == 1:
        auto_sizes: dict[int, int] = {}
        if src_f is not None:
            for cid in distinct:
                auto_sizes[int(cid)] = _DEFAULT_SURFACE_POINT_SIZE
        if point_size_overrides and src_f is not None:
            # At least one cloud has a manual override: rasterize + splat
            # each source cloud independently at its own size (the default
            # splat size, unless overridden), then merge depth-aware (same
            # rule as _depth_aware_splat: whichever is frontmost per pixel
            # wins).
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
                depth_i, rgb_i = _depth_aware_splat(depth_i, rgb_i, size_i)
                take = depth_i > pix_depth
                pix_depth[take] = depth_i[take]
                pix_rgb[take] = rgb_i[take]
        else:
            # No overrides: every point renders uniformly at the default
            # splat size, in one pass -- no per-cloud masking/looping needed.
            pix_depth, pix_rgb = _rasterize_depth_rgb(
                u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows
            )
            pix_depth, pix_rgb = _depth_aware_splat(
                pix_depth, pix_rgb, _DEFAULT_SURFACE_POINT_SIZE
            )
    else:
        auto_sizes = {}
        pix_depth, pix_rgb = _rasterize_depth_rgb(
            u_f, v_f, w_f, c_f, u_min, v_min, cell_size, n_cols, n_rows
        )
        # Depth-aware splat: give each point a (point_size)² footprint, but a
        # far point can never overwrite a nearer one (fixes the streaking
        # from the old last-write square kernel).
        pix_depth, pix_rgb = _depth_aware_splat(pix_depth, pix_rgb, point_size)

    # Close interior pinholes from the nearest filled pixel (depth-aware); the
    # exterior background stays white.  Lets sparse photogrammetry roofs read as
    # a solid surface once the splat has connected the points into a mass.
    # Radius scales with cell_size so the real-world gap width this bridges
    # doesn't shrink on finer grids (see _close_radius_px).
    _fill_interior_holes(pix_depth, pix_rgb, _close_radius_px(cell_size))

    # Compose: white where still empty (exterior + holes with no filled neighbour).
    buf = np.where((pix_depth > -np.inf)[:, :, None], pix_rgb, np.uint8(255))

    # Flip vertically: row 0 = top of image = max v
    img_data = np.flipud(buf)
    img = Image.fromarray(img_data.astype(np.uint8), mode="RGB")
    return img, u_min, u_max, v_min, v_max, cell_size, auto_sizes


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
) -> Image.Image:
    """Overlay thick black marks at points within cut_half_width of the section plane.

    Creates a bold section-cut line effect for architectural cut sections.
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
    uf_row = (unique_flat // n_cols).astype(np.int32)
    uf_col = (unique_flat % n_cols).astype(np.int32)

    arr = np.array(img)
    black = np.uint8(0) if img.mode == "L" else np.zeros(3, dtype=np.uint8)
    half = point_size // 2
    for dr in range(-half, half + 1):
        for dc in range(-half, half + 1):
            r = np.clip(uf_row + dr, 0, n_rows - 1)
            c = np.clip(uf_col + dc, 0, n_cols - 1)
            arr[r, c] = black
    return Image.fromarray(arr, img.mode)
