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
"""

import numpy as np
from PIL import Image

from .geometry import project_to_plane


_MARGIN_FRAC = 0.10  # proportional margin added to EACH side of the image
_MAX_GRID_CELLS = 400_000_000  # guard against pathologically large grids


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

    Returns:
        img           : PIL Image, mode='L', 8-bit greyscale
                        White = empty, dark = dense (like pencil on paper)
                        Row 0 = top of image = maximum v (up or north)
        u_min, u_max  : extent of the image in u direction (metres)
        v_min, v_max  : extent of the image in v direction (metres)

    Raises:
        ValueError if no points are found in the slab.
    """
    u, v, w = project_to_plane(points, origin, u_hat, v_hat, n_hat)

    # --- Slab filter ---
    mask = (w >= w_min) & (w <= w_max)
    u_f = u[mask]
    v_f = v[mask]
    w_f = w[mask]

    if len(u_f) == 0:
        raise ValueError(
            f"No points found in slab (w_min={w_min:.3f}, w_max={w_max:.3f}). "
            "Check slab_depth and section placement."
        )

    # --- Grid bounds (outlier clip + proportional margin) ---
    u_min, u_max, v_min, v_max, n_cols, n_rows = _compute_grid_bounds(
        u_f, v_f, cell_size, clip_percentile, padding_m
    )

    # --- Pixel indices for each filtered point ---
    col_idx, row_idx = _project_to_pixels(
        u_f, v_f, u_min, v_min, cell_size, n_cols, n_rows
    )

    # --- Voxel layer index ---
    depth_range = w_max - w_min
    if depth_range < 1e-9:
        layer_idx = np.zeros(len(w_f), dtype=np.int32)
    else:
        layer_idx = np.clip(
            ((w_f - w_min) / depth_range * n_voxel_layers).astype(np.int32),
            0, n_voxel_layers - 1,
        )

    # --- Vectorised voxel accumulation ---
    # Encode each point as a unique 3D voxel integer:
    #   vox = (row * n_cols + col) * n_voxel_layers + layer
    flat_2d = row_idx.astype(np.int64) * n_cols + col_idx.astype(np.int64)
    vox_3d  = flat_2d * np.int64(n_voxel_layers) + layer_idx.astype(np.int64)

    # Deduplicate: each voxel counted at most once regardless of point density
    unique_3d = np.unique(vox_3d)

    # 2D cell index for each unique voxel
    unique_2d = (unique_3d // n_voxel_layers).astype(np.int64)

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
    # that would otherwise create large empty areas above the building.
    z_lo = float(np.quantile(points[:, 2], 0.0001))
    z_hi = float(np.quantile(points[:, 2], 0.9999))
    pts  = points[(points[:, 2] >= z_lo) & (points[:, 2] <= z_hi)]
    img, u_min, u_max, v_min, v_max = generate_xray(
        pts, origin, u_hat, v_hat, n_hat, cell_size, y_min, y_max, n_voxel_layers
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


def _depth_aware_splat(
    pix_depth: np.ndarray, pix_rgb: np.ndarray, point_size: int
) -> tuple[np.ndarray, np.ndarray]:
    """Stamp each filled pixel over a (point_size)² footprint, depth-arbitrated.

    A target pixel is overwritten only when the splatting point's w (depth) is
    greater than whatever already occupies it, so a far point can never smear
    over a nearer surface — the failure mode of the old last-write square kernel,
    which produced horizontal streaks on sparse clouds.  The result is
    order-independent: each target keeps the colour of the frontmost source point
    in its footprint.  Returns (depth, rgb) 2D buffers.
    """
    out_d = pix_depth.copy()
    out_c = pix_rgb.copy()
    half = max(0, point_size // 2)
    if half == 0:
        return out_d, out_c
    n_rows, n_cols = pix_depth.shape
    for dr in range(-half, half + 1):
        for dc in range(-half, half + 1):
            if dr == 0 and dc == 0:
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


def _fill_interior_holes(out_d: np.ndarray, out_c: np.ndarray) -> None:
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

    # Flood the exterior: empty pixels connected to the border (4-connectivity).
    exterior = np.zeros((n_rows, n_cols), dtype=bool)
    exterior[0, :] = exterior[-1, :] = True
    exterior[:, 0] = exterior[:, -1] = True
    exterior &= empty
    max_iters = n_rows + n_cols
    for _ in range(max_iters):
        grown = exterior.copy()
        grown[1:, :]  |= exterior[:-1, :]
        grown[:-1, :] |= exterior[1:, :]
        grown[:, 1:]  |= exterior[:, :-1]
        grown[:, :-1] |= exterior[:, 1:]
        grown &= empty
        if np.array_equal(grown, exterior):
            break
        exterior = grown

    work = empty & ~exterior        # interior holes only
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
) -> tuple[Image.Image, float, float, float, float, float]:
    """
    Depth-buffer surface render: per pixel, keep the point with the highest w
    (outward normal = closest to the scanner / camera side).

    Args:
        points     : (N, 3) float64 point cloud
        colors     : (N, 3) uint8 RGB, or None → mid-grey fallback
        origin/u_hat/v_hat/n_hat : plane geometry (same as generate_xray)
        cell_size  : pixel size in metres (treated as the *minimum* when auto_cell)
        w_min/w_max: slab extent in n_hat direction
        point_size : square footprint per point in pixels (1 = single pixel)
        auto_cell  : if True, coarsen cell_size to the in-slab point density so
                     sparse clouds (e.g. photogrammetry roofs) fill in; never goes
                     finer than the given cell_size

    Returns:
        img        : PIL Image, mode='RGB', white background
        u_min, u_max, v_min, v_max : image extents in metres
        cell_size  : the effective pixel size used (may be coarser if auto_cell)
    """
    u, v, w = project_to_plane(points, origin, u_hat, v_hat, n_hat)

    mask = (w >= w_min) & (w <= w_max)
    u_f = u[mask]
    v_f = v[mask]
    w_f = w[mask]
    c_f = colors[mask] if colors is not None else None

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

    col_idx, row_idx = _project_to_pixels(
        u_f, v_f, u_min, v_min, cell_size, n_cols, n_rows
    )
    flat_idx = row_idx.astype(np.int64) * n_cols + col_idx.astype(np.int64)

    # Depth buffer: find the frontmost (max-w) point per pixel using maximum.at
    depth = np.full(n_rows * n_cols, -np.inf, dtype=np.float64)
    np.maximum.at(depth, flat_idx, w_f)

    # Winner mask: each point that equals the max w at its pixel
    winner_mask = w_f == depth[flat_idx]

    # Fallback to mid-grey when the cloud has no RGB data
    rgb_f = c_f if c_f is not None else np.full((len(w_f), 3), 128, dtype=np.uint8)

    # Per-pixel depth buffer (max w) and winner colour.  Empty pixels keep
    # depth = -inf so they never win a splat or hole-fill comparison.
    pix_depth = depth.reshape(n_rows, n_cols)
    pix_rgb = np.zeros((n_rows * n_cols, 3), dtype=np.uint8)
    pix_rgb[flat_idx[winner_mask]] = rgb_f[winner_mask]
    pix_rgb = pix_rgb.reshape(n_rows, n_cols, 3)

    # Depth-aware splat: give each point a (point_size)² footprint, but a far
    # point can never overwrite a nearer one (fixes the streaking from the old
    # last-write square kernel).
    out_d, out_c = _depth_aware_splat(pix_depth, pix_rgb, point_size)

    # Close interior pinholes from the nearest filled pixel (depth-aware); the
    # exterior background stays white.  Lets sparse photogrammetry roofs read as
    # a solid surface once the splat has connected the points into a mass.
    _fill_interior_holes(out_d, out_c)

    # Compose: white where still empty (exterior + holes with no filled neighbour).
    buf = np.where((out_d > -np.inf)[:, :, None], out_c, np.uint8(255))

    # Flip vertically: row 0 = top of image = max v
    img_data = np.flipud(buf)
    img = Image.fromarray(img_data.astype(np.uint8), mode="RGB")
    return img, u_min, u_max, v_min, v_max, cell_size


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
    u, v, w = project_to_plane(points, origin, u_hat, v_hat, n_hat)
    mask = np.abs(w) <= cut_half_width
    u_c = u[mask]
    v_c = v[mask]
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
