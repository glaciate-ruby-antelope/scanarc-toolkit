"""
Auto-detection of room footprints, minimum-area bounding rectangles, and
floor/ceiling heights from a plan's point cloud.

Feeds the FreeCAD macro's per-room rectangle + text annotations
(freecad_macro.py's `_create_space_once`) -- every value here is
auto-detected, never typed in by the user (cloud2section's design
philosophy: generate with as little user input as possible; refinement
happens by hand in FreeCAD afterward).

Algorithm summary:
  1. Segment room footprints from the plan's own X-ray-style voxel-density
     grid (projection.compute_density_grid) at a FIXED, coarse resolution
     (_ROOM_DETECT_CELL_SIZE_M), independent of the plan's render cell_size
     -- walls are the dense, connected regions; rooms are the enclosed
     low-density regions (4-connected components not touching the grid
     border, which is always exterior thanks to the plan's own proportional
     margin).
  2. Fit each room's convex hull and its minimum-area bounding rectangle
     (rotating calipers) -- the rectangle is what gets drawn in FreeCAD;
     the room's reported area always comes from the exact pixel count, not
     the rectangle, so it stays correct regardless of how well the
     rectangle approximates an irregular room.
  3. Re-project the plan's FULL-HEIGHT point cloud (not the render slab --
     a plan's render band is a thin cut for showing wall cross-sections,
     nowhere near a real room height) into the same grid to assign each
     point to a room, then histogram each room's Z values to find its
     floor and ceiling as density peaks.
  4. Apply three skip filters (too small/leaked, non-rectangular, no
     ceiling peak found) -- skipped candidates are left for the user to
     handle by hand in FreeCAD, and contribute a warning instead of a
     result.

All numpy-only, no new dependency (matches the app's existing minimal-deps
posture -- only ezdxf/ifcopenshell earned core-dep status, each for a whole
export format).
"""

from dataclasses import dataclass

import numpy as np

from .projection import compute_density_grid, _project_to_pixels, _chunk_pts


# ── Tunable constants ──────────────────────────────────────────────────────
# Documented heuristics, expect tuning against real projects -- same style
# as projection.py's _MARGIN_FRAC / outlier-clip percentile & gap constants.

_ROOM_DETECT_CELL_SIZE_M = 0.05  # fixed detection grid, independent of render cell_size
_WALL_DENSITY_FRAC       = 0.15  # fraction of the grid's max density counted as "wall"
_MIN_ROOM_AREA_M2        = 1.5   # smaller candidates are noise/closets -- skip
_MAX_ROOM_AREA_FRAC      = 0.6   # candidate exceeding this fraction of the grid's total
                                  # free-space footprint has likely leaked through an
                                  # open doorway into the exterior -- skip
_MAX_RECT_OVERFILL_FRAC  = 1.4   # min-area-rect area / true pixel area; above this the
                                  # room isn't well approximated by a rectangle -- skip
_FLOOR_CEILING_BIN_M     = 0.03  # Z-histogram bin size for floor/ceiling peak-finding
_MIN_ROOM_HEIGHT_M       = 1.8   # sanity floor: a ceiling peak must clear this above the
                                  # floor peak, or it's rejected (no qualifying peak)
_MAX_ROOM_HEIGHT_M       = 4.5   # sanity ceiling: a candidate peak further above the floor
                                  # than this is rejected too -- without this, a multi-
                                  # story building's floor/ceiling slabs from OTHER
                                  # stories (same XY footprint, stacked in Z) get picked
                                  # up as "the ceiling" of this room (real bug, found
                                  # against an actual 3-story test scan: an unbounded
                                  # search returned a ~9.7 m "height")
_FLOOR_SEARCH_MARGIN_M   = 2.0   # a room's floor is assumed to lie no more than this far
                                  # below the plan's own z_bottom -- bounds the floor/
                                  # ceiling search window so it can't reach into a
                                  # different story's slab (see _MAX_ROOM_HEIGHT_M above)
_CEILING_SEARCH_MARGIN_M = 3.0   # ceiling assumed no more than this far above z_top
_FLOOR_SEARCH_FRAC       = 0.4   # floor peak is searched within the bottom this-fraction
                                  # of a room's occupied Z range (never the global argmax
                                  # -- a room with a dense flat ceiling could otherwise
                                  # have its "floor" detected at ceiling height)
_KEY_GRID_M              = 1.0   # world-origin-anchored rounding grid for stable FreeCAD
                                  # object identity across re-detections (see
                                  # _room_key's docstring)
_WALL_CLOSE_ITERS        = 2     # binary closing (dilate then erode) applied to the wall
                                  # mask before segmentation, to plug small 1-2 cell gaps
                                  # from sampling noise (grazing-angle coverage, thin walls
                                  # under-sampled at the fixed 5 cm grid) that would
                                  # otherwise bridge two rooms into one. A genuine doorway
                                  # opening (typically >= 0.7 m = 14 cells) is far too wide
                                  # to be closed by this and is still handled by the
                                  # leaked-area skip filter below.


@dataclass
class RoomResult:
    key: str            # stable FreeCAD identity, world-origin-anchored (see _room_key)
    name: str            # display name, e.g. "Room 1" -- cosmetic only, not identity
    cx: float; cy: float          # rectangle centre, world metres
    width: float; length: float   # rectangle footprint, metres
    angle_deg: float               # rectangle rotation, degrees CCW from +X
    floor_z_m: float                # detected floor elevation, metres (project Z0 = 0)
    height_m: float                 # detected floor-to-ceiling height, metres
    area_m2: float                  # exact, from the pixel mask -- never the rectangle


def _room_key(cx: float, cy: float) -> str:
    """Stable identity for a room's FreeCAD objects across re-detections.

    Rounded to a _KEY_GRID_M grid anchored at the world/project origin
    (0, 0) -- deliberately NOT at the detection grid's own u_min/v_min,
    which can drift by sub-pixel amounts between runs as
    _compute_grid_bounds' percentile/gap-connected clip reacts to new
    points. An origin-anchored key is completely insensitive to that
    drift. A genuine room-boundary change large enough to cross the grid
    boundary mints a new key (and a second rectangle appears near the
    first) -- an accepted, infrequent limitation; cleanup is a FreeCAD
    action (delete the stale object), not a cloud2section round-trip.
    """
    return f"Space_{int(round(cx / _KEY_GRID_M))}_{int(round(cy / _KEY_GRID_M))}"


def _binary_dilate(mask: np.ndarray) -> np.ndarray:
    """One iteration of 4-connected binary dilation, pure numpy (no scipy)."""
    out = mask.copy()
    out[1:, :] |= mask[:-1, :]
    out[:-1, :] |= mask[1:, :]
    out[:, 1:] |= mask[:, :-1]
    out[:, :-1] |= mask[:, 1:]
    return out


def _binary_close(mask: np.ndarray, iterations: int) -> np.ndarray:
    """Binary closing (dilate N times, then erode N times) -- plugs small
    gaps in `mask` without growing its overall extent. Erosion is dilation
    of the complement, complemented back (standard identity)."""
    out = mask
    for _ in range(iterations):
        out = _binary_dilate(out)
    for _ in range(iterations):
        out = ~_binary_dilate(~out)
    return out


def _label_components(free_mask: np.ndarray) -> np.ndarray:
    """4-connected component labeling via a hand-rolled flood fill (no
    scipy). The detection grid is small at the fixed 5 cm resolution (a
    40x20 m plan is 800x400 cells), so a plain Python/numpy flood fill is
    fast enough -- the same reasoning projection.py documents for why an
    equivalent flood fill must never run on the (much finer) render grid.

    Returns an int array the same shape as `free_mask`: 0 = not free, else
    a 1-based component id.
    """
    n_rows, n_cols = free_mask.shape
    labels = np.zeros((n_rows, n_cols), dtype=np.int32)
    next_label = 0
    for r0 in range(n_rows):
        for c0 in range(n_cols):
            if not free_mask[r0, c0] or labels[r0, c0] != 0:
                continue
            next_label += 1
            stack = [(r0, c0)]
            labels[r0, c0] = next_label
            while stack:
                r, c = stack.pop()
                for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nr, nc = r + dr, c + dc
                    if (0 <= nr < n_rows and 0 <= nc < n_cols
                            and free_mask[nr, nc] and labels[nr, nc] == 0):
                        labels[nr, nc] = next_label
                        stack.append((nr, nc))
    return labels


def _convex_hull(points_xy: np.ndarray) -> np.ndarray:
    """Andrew's monotone chain convex hull. `points_xy` is (N, 2); returns
    hull vertices (M, 2) in CCW order (M < 3 only for a degenerate,
    near-empty input)."""
    pts = np.unique(points_xy, axis=0)
    if len(pts) < 3:
        return pts
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list = []
    for p in pts[::-1]:
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return np.array(hull)


def _min_area_rect(hull: np.ndarray) -> tuple[float, float, float, float, float]:
    """Minimum-area bounding rectangle of a convex hull via rotating
    calipers: for each hull edge direction, project all hull points onto
    that edge's axis + its perpendicular, take the bounding box in that
    rotated frame, keep the orientation with the smallest area.

    Returns (cx, cy, width, length, angle_deg) in the same units as `hull`.
    """
    if len(hull) < 3:
        xs = hull[:, 0] if len(hull) else np.array([0.0])
        ys = hull[:, 1] if len(hull) else np.array([0.0])
        return (
            float((xs.min() + xs.max()) / 2), float((ys.min() + ys.max()) / 2),
            float(xs.max() - xs.min()), float(ys.max() - ys.min()), 0.0,
        )
    n = len(hull)
    best_area = None
    best = None
    for i in range(n):
        p0, p1 = hull[i], hull[(i + 1) % n]
        edge = p1 - p0
        edge_len = float(np.hypot(edge[0], edge[1]))
        if edge_len < 1e-9:
            continue
        ux, uy = edge[0] / edge_len, edge[1] / edge_len   # edge-aligned axis
        vx, vy = -uy, ux                                    # perpendicular axis
        proj_u = hull[:, 0] * ux + hull[:, 1] * uy
        proj_v = hull[:, 0] * vx + hull[:, 1] * vy
        u_min, u_max = float(proj_u.min()), float(proj_u.max())
        v_min, v_max = float(proj_v.min()), float(proj_v.max())
        width, length = u_max - u_min, v_max - v_min
        area = width * length
        if best_area is None or area < best_area:
            best_area = area
            cu, cv = (u_min + u_max) / 2, (v_min + v_max) / 2
            cx = cu * ux + cv * vx
            cy = cu * uy + cv * vy
            angle_deg = float(np.degrees(np.arctan2(uy, ux)))
            best = (cx, cy, width, length, angle_deg)
    return best


def _detect_floor_ceiling(z_values: np.ndarray) -> tuple[float, float] | None:
    """Z-histogram peak-finding for one room's points.

    Floor = the strongest density peak within the bottom
    `_FLOOR_SEARCH_FRAC` of the room's occupied Z range (restricted, not a
    global argmax -- a room with unusually dense ceiling returns could
    otherwise have its "floor" misdetected at ceiling height). Ceiling =
    the highest-Z bin that clears an occupancy threshold (same
    `count >= max(4, N * 1e-6)` idiom `_connected_range` uses for outlier
    trimming in projection.py) and sits at least `_MIN_ROOM_HEIGHT_M` above
    the floor peak.

    Returns None (skip this room) if there isn't enough data, the occupied
    range can't possibly hold a room, or no qualifying ceiling peak exists
    (open/double-height space, or poor scan coverage there).
    """
    if len(z_values) < 20:
        return None
    z_min, z_max = float(z_values.min()), float(z_values.max())
    if z_max - z_min < _MIN_ROOM_HEIGHT_M:
        return None

    n_bins = max(1, int(np.ceil((z_max - z_min) / _FLOOR_CEILING_BIN_M)))
    counts, edges = np.histogram(z_values, bins=n_bins, range=(z_min, z_max))
    centers = (edges[:-1] + edges[1:]) / 2

    lower_cutoff = z_min + _FLOOR_SEARCH_FRAC * (z_max - z_min)
    lower_mask = centers <= lower_cutoff
    if not lower_mask.any():
        return None
    masked_counts = np.where(lower_mask, counts, -1)
    floor_z = float(centers[int(np.argmax(masked_counts))])

    occ_thresh = max(4.0, len(z_values) * 1e-6)
    occupied = counts >= occ_thresh
    plausible = (
        occupied
        & (centers >= floor_z + _MIN_ROOM_HEIGHT_M)
        & (centers <= floor_z + _MAX_ROOM_HEIGHT_M)
    )
    ceiling_candidates = np.where(plausible)[0]
    if len(ceiling_candidates) == 0:
        return None
    # The STRONGEST peak within the plausible height window (most points),
    # not merely the nearest or farthest -- a real ceiling is a substantial
    # horizontal surface, so this is robust to weak, roughly-uniform noise
    # (e.g. a handful of wall points whose XY cell sits right on a room's
    # segmentation boundary) leaking a few points into intermediate bins.
    # Combined with the _MAX_ROOM_HEIGHT_M-bounded window above, this also
    # stays robust on a multi-story building: another story's own slab is
    # usually excluded by the window bound before "strongest" ever needs to
    # discriminate against it.
    masked_ceiling_counts = np.where(plausible, counts, -1)
    ceiling_z = float(centers[int(np.argmax(masked_ceiling_counts))])
    return floor_z, ceiling_z


def _assign_room_z(
    points: np.ndarray,
    label_grid: np.ndarray,
    u_min: float,
    v_min: float,
    cell_size: float,
    n_rooms: int,
) -> list[np.ndarray]:
    """Bucket every point's Z value by which room's footprint its (x, y)
    falls into (label 0 = none, ignored). Chunked over the FULL point cloud
    (RAM-bounded, matching projection.py's `_chunk_pts` convention) since
    this reads every point regardless of the plan's render slab --
    floor/ceiling live outside that slab.

    Returns a list of length `n_rooms + 1` (index 0 unused) of float32 Z
    arrays, one per room.
    """
    n_rows, n_cols = label_grid.shape
    buckets: list[list[np.ndarray]] = [[] for _ in range(n_rooms + 1)]
    chunk = _chunk_pts()
    for s in range(0, len(points), chunk):
        chunk_pts = points[s:s + chunk]
        col_idx, row_idx = _project_to_pixels(
            chunk_pts[:, 0], chunk_pts[:, 1], u_min, v_min, cell_size, n_cols, n_rows,
        )
        room_ids = label_grid[row_idx, col_idx]
        for rid in range(1, n_rooms + 1):
            mask = room_ids == rid
            if mask.any():
                buckets[rid].append(chunk_pts[mask, 2].astype(np.float32))
    return [
        (np.concatenate(b) if b else np.empty(0, dtype=np.float32))
        for b in buckets
    ]


def detect_rooms(
    points: np.ndarray,
    z_bottom: float,
    z_top: float,
    n_voxel_layers: int = 64,
) -> tuple[list[RoomResult], list[str]]:
    """Auto-detect room footprints + floor/ceiling heights for one plan.

    `points` is the plan's full per-plan cloud subset (world XYZ, NOT
    filtered to [z_bottom, z_top] -- floor/ceiling detection needs each
    room's full vertical extent, which lies outside the plan's thin render
    slab). `z_bottom`/`z_top` are only used for the wall/room SEGMENTATION
    grid, matching the plan's own render slab (where walls show as dense
    cross-sections).

    Plans are always world-axis-aligned in this app (origin=0, u_hat=X,
    v_hat=Y, n_hat=Z -- see cli.py's `_process_plan`), so this hardcodes
    that rather than accepting a generic plane.

    Returns (results, warnings). `results` covers only ACCEPTED rooms;
    every skipped candidate (too small/leaked, non-rectangular, no ceiling
    peak) contributes a human-readable line to `warnings` instead -- the
    user's "small spaces or spaces with complex geometry, treated manually
    in FreeCAD" bucket.
    """
    warnings: list[str] = []
    origin = np.zeros(3)
    u_hat = np.array([1.0, 0.0, 0.0])
    v_hat = np.array([0.0, 1.0, 0.0])
    n_hat = np.array([0.0, 0.0, 1.0])

    try:
        grid = compute_density_grid(
            points, origin, u_hat, v_hat, n_hat,
            cell_size=_ROOM_DETECT_CELL_SIZE_M, w_min=z_bottom, w_max=z_top,
            n_voxel_layers=n_voxel_layers,
        )
    except ValueError:
        return [], ["room detection: no points found in the plan's slab"]

    counts = grid.counts
    max_count = float(counts.max())
    if max_count <= 0:
        return [], ["room detection: empty density grid"]
    wall_mask = counts >= _WALL_DENSITY_FRAC * max_count
    wall_mask = _binary_close(wall_mask, _WALL_CLOSE_ITERS)
    free_mask = ~wall_mask

    labels = _label_components(free_mask)
    n_rows, n_cols = labels.shape

    # Drop any component touching the grid border -- always exterior,
    # thanks to the plan's own proportional margin (_compute_grid_bounds).
    border_ids = (
        set(labels[0, :].tolist()) | set(labels[-1, :].tolist())
        | set(labels[:, 0].tolist()) | set(labels[:, -1].tolist())
    )
    border_ids.discard(0)

    total_free_area_m2 = int(free_mask.sum()) * grid.cell_size ** 2
    cell_area = grid.cell_size ** 2

    candidates = []
    max_label = int(labels.max()) if labels.size else 0
    for lbl in range(1, max_label + 1):
        if lbl in border_ids:
            continue
        mask = labels == lbl
        pixel_count = int(mask.sum())
        area_m2 = pixel_count * cell_area
        if area_m2 < _MIN_ROOM_AREA_M2:
            warnings.append(f"room detection: skipped a {area_m2:.1f} m² region (too small)")
            continue
        if area_m2 > _MAX_ROOM_AREA_FRAC * total_free_area_m2:
            warnings.append(
                f"room detection: skipped a {area_m2:.1f} m² region "
                "(likely leaked into the exterior through an opening)"
            )
            continue

        rows, cols = np.nonzero(mask)
        xs = grid.u_min + (cols + 0.5) * grid.cell_size
        ys = grid.v_min + (rows + 0.5) * grid.cell_size
        cell_centers = np.column_stack([xs, ys])
        centroid = cell_centers.mean(axis=0)

        hull = _convex_hull(cell_centers)
        rect_cx, rect_cy, rect_w, rect_l, angle_deg = _min_area_rect(hull)
        rect_area = rect_w * rect_l
        if rect_area > _MAX_RECT_OVERFILL_FRAC * area_m2:
            warnings.append(
                f"room detection: skipped a {area_m2:.1f} m² region "
                "(non-rectangular -- not well approximated by a rectangle)"
            )
            continue

        candidates.append({
            "mask": mask, "area_m2": area_m2, "centroid": centroid,
            "rect": (rect_cx, rect_cy, rect_w, rect_l, angle_deg),
        })

    if not candidates:
        return [], warnings

    # Compact 1..n label grid restricted to accepted candidates, for the
    # point -> room Z-bucketing pass below.
    label_grid = np.zeros((n_rows, n_cols), dtype=np.int32)
    for i, cand in enumerate(candidates, start=1):
        label_grid[cand["mask"]] = i

    z_buckets = _assign_room_z(
        points, label_grid, grid.u_min, grid.v_min, grid.cell_size, len(candidates),
    )

    # Bound the floor/ceiling search window around the plan's own slab
    # rather than searching the room's ENTIRE point column -- on a
    # multi-story building, the same XY footprint carries other stories'
    # floor/ceiling slabs too, which an unbounded search can mistake for
    # this room's own ceiling (see _MAX_ROOM_HEIGHT_M's comment).
    search_lo = z_bottom - _FLOOR_SEARCH_MARGIN_M
    search_hi = z_top + _CEILING_SEARCH_MARGIN_M

    results: list[RoomResult] = []
    room_num = 0
    for i, cand in enumerate(candidates, start=1):
        z_room = z_buckets[i]
        z_room = z_room[(z_room >= search_lo) & (z_room <= search_hi)]
        fc = _detect_floor_ceiling(z_room)
        if fc is None:
            warnings.append(
                f"room detection: skipped a {cand['area_m2']:.1f} m² region "
                "(no clear floor/ceiling detected)"
            )
            continue
        floor_z, ceiling_z = fc
        room_num += 1
        cx, cy = cand["centroid"]
        rect_cx, rect_cy, rect_w, rect_l, angle_deg = cand["rect"]
        results.append(RoomResult(
            key=_room_key(float(cx), float(cy)),
            name=f"Room {room_num}",
            cx=rect_cx, cy=rect_cy, width=rect_w, length=rect_l, angle_deg=angle_deg,
            floor_z_m=floor_z, height_m=ceiling_z - floor_z, area_m2=cand["area_m2"],
        ))
    return results, warnings
