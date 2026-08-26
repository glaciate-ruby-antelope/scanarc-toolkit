"""Room auto-detection (rooms.py): segmentation, min-area rectangle fit,
floor/ceiling peak-finding, and the FreeCAD create-once identity key."""

import numpy as np

from cloud2section import rooms


# ── connected-component segmentation ──────────────────────────────────────

def test_label_components_separates_disconnected_regions():
    # 7x7 grid: a horizontal wall (row 3, all-wall) splits top from bottom.
    free = np.ones((7, 7), dtype=bool)
    free[3, :] = False
    labels = rooms._label_components(free)
    top_label = labels[0, 0]
    bottom_label = labels[6, 0]
    assert top_label != 0 and bottom_label != 0
    assert top_label != bottom_label
    assert (labels[:3, :] == top_label).all()
    assert (labels[4:, :] == bottom_label).all()


def test_label_components_single_blob_when_fully_connected():
    free = np.ones((5, 5), dtype=bool)
    labels = rooms._label_components(free)
    assert len(np.unique(labels)) == 1  # every cell shares one label


def test_binary_close_plugs_small_gap():
    # A wall ring around a 3x3 interior, with a single-cell gap in the wall.
    wall = np.ones((9, 9), dtype=bool)
    wall[1:8, 1:8] = False
    wall[0, 4] = False  # a 1-cell gap in the top wall, bridging interior<->exterior
    closed = rooms._binary_close(wall, rooms._WALL_CLOSE_ITERS)
    free = ~closed
    labels = rooms._label_components(free)
    interior_label = labels[4, 4]
    exterior_label = labels[0, 0]
    assert interior_label != 0
    assert interior_label != exterior_label, "the 1-cell gap should be closed"


# ── convex hull + minimum-area bounding rectangle ─────────────────────────

def test_convex_hull_of_rectangle_grid():
    xs, ys = np.meshgrid(np.linspace(0, 4, 9), np.linspace(0, 2, 5))
    pts = np.column_stack([xs.ravel(), ys.ravel()])
    hull = rooms._convex_hull(pts)
    assert (hull[:, 0].min(), hull[:, 0].max()) == (0.0, 4.0)
    assert (hull[:, 1].min(), hull[:, 1].max()) == (0.0, 2.0)
    assert len(hull) == 4  # axis-aligned rectangle -> 4 corners


def test_min_area_rect_axis_aligned():
    hull = np.array([[0.0, 0.0], [4.0, 0.0], [4.0, 2.0], [0.0, 2.0]])
    cx, cy, w, l, angle = rooms._min_area_rect(hull)
    assert (cx, cy) == (2.0, 1.0)
    assert sorted([round(w, 6), round(l, 6)]) == [2.0, 4.0]
    assert angle % 90.0 == 0.0


def test_min_area_rect_rotated_matches_original_dimensions():
    theta = np.radians(30.0)
    w0, l0 = 3.0, 5.0
    local = np.array([[-w0/2, -l0/2], [w0/2, -l0/2], [w0/2, l0/2], [-w0/2, l0/2]])
    rot = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    hull = local @ rot.T + np.array([10.0, -5.0])
    cx, cy, w, l, angle = rooms._min_area_rect(hull)
    assert abs(cx - 10.0) < 1e-6 and abs(cy - (-5.0)) < 1e-6
    assert sorted([round(w, 6), round(l, 6)]) == [3.0, 5.0]
    assert w * l - w0 * l0 < 1e-6  # area matches, not inflated


# ── floor/ceiling peak detection ──────────────────────────────────────────

def _floor_ceiling_cloud(floor_z=0.0, ceiling_z=2.5, n_floor=4000, n_ceiling=2000, seed=0):
    rng = np.random.default_rng(seed)
    z = np.concatenate([
        rng.normal(floor_z, 0.01, n_floor),
        rng.normal(ceiling_z, 0.01, n_ceiling),
    ])
    return z.astype(np.float32)


def test_detect_floor_ceiling_finds_two_clean_peaks():
    z = _floor_ceiling_cloud(floor_z=0.02, ceiling_z=2.51)
    result = rooms._detect_floor_ceiling(z)
    assert result is not None
    floor_z, ceiling_z = result
    assert abs(floor_z - 0.02) < 0.05
    assert abs(ceiling_z - 2.51) < 0.05


def test_detect_floor_ceiling_ignores_dense_ceiling_when_finding_floor():
    # More ceiling returns than floor returns -- floor must still win the
    # floor slot because the search is restricted to the lower portion of
    # the range, never a global argmax.
    z = _floor_ceiling_cloud(floor_z=0.0, ceiling_z=2.5, n_floor=1000, n_ceiling=8000)
    floor_z, ceiling_z = rooms._detect_floor_ceiling(z)
    assert abs(floor_z - 0.0) < 0.05
    assert abs(ceiling_z - 2.5) < 0.05


def test_detect_floor_ceiling_too_few_points():
    assert rooms._detect_floor_ceiling(np.array([0.0, 1.0, 2.0], dtype=np.float32)) is None


def test_detect_floor_ceiling_no_qualifying_ceiling_returns_none():
    # Only a floor cluster plus sparse uniform noise above it -- nothing
    # dense enough (or high enough above the floor) to count as a ceiling.
    rng = np.random.default_rng(1)
    z = np.concatenate([
        rng.normal(0.0, 0.01, 4000),
        rng.uniform(0.3, 1.5, 50),   # sparse noise, and below the 1.8 m sanity floor
    ]).astype(np.float32)
    assert rooms._detect_floor_ceiling(z) is None


# ── stable FreeCAD identity key ────────────────────────────────────────────

def test_room_key_stable_under_small_drift():
    # Both centroids round to the same 1 m cell -- small drift (e.g. from
    # _compute_grid_bounds reacting to slightly different input points)
    # must not mint a new FreeCAD object key.
    assert rooms._room_key(2.52, 3.02) == rooms._room_key(2.58, 2.97)


def test_room_key_changes_across_grid_boundary():
    # A genuine, larger shift crossing a 1 m boundary DOES mint a new key --
    # accepted, documented limitation (see _room_key's docstring), not a bug.
    assert rooms._room_key(2.4, 3.0) != rooms._room_key(2.6, 3.0)


def test_room_key_anchored_at_world_origin_not_grid_bounds():
    # The key must depend only on the room's own centroid, never on where
    # the caller's grid happens to start.
    assert rooms._room_key(0.4, 0.4) == "Space_0_0"
    assert rooms._room_key(-0.4, -0.4) == "Space_0_0"


# ── end-to-end detection on a synthetic floor plan ────────────────────────

def _wall_pts(rng, x0, x1, y0, y1, n):
    x = rng.uniform(x0, x1, n)
    y = rng.uniform(y0, y1, n)
    z = rng.uniform(0.0, 2.5, n)
    return np.column_stack([x, y, z])


def _floor_or_ceiling_pts(rng, x0, x1, y0, y1, n, z, jitter=0.02):
    x = rng.uniform(x0, x1, n)
    y = rng.uniform(y0, y1, n)
    zz = rng.uniform(z - jitter, z + jitter, n)
    return np.column_stack([x, y, zz])


def _two_room_cloud(seed=0):
    """A 10x6 m building split by a dividing wall at x=5 into two ~4.6x5.6 m
    rooms, floor at z=0, ceiling at z=2.5. Small but dense enough for the
    wall-closing step to isolate both rooms reliably (validated by hand
    against a much larger version of this same cloud)."""
    rng = np.random.default_rng(seed)
    wt = 0.15
    parts = [
        _wall_pts(rng, -wt, 10 + wt, -wt, wt, 30000),
        _wall_pts(rng, -wt, 10 + wt, 6 - wt, 6 + wt, 30000),
        _wall_pts(rng, -wt, wt, -wt, 6 + wt, 22000),
        _wall_pts(rng, 10 - wt, 10 + wt, -wt, 6 + wt, 22000),
        _wall_pts(rng, 5 - wt / 2, 5 + wt / 2, -wt, 6 + wt, 22000),
        _floor_or_ceiling_pts(rng, 0.2, 4.8, 0.2, 5.8, 6000, 0.0),
        _floor_or_ceiling_pts(rng, 0.2, 4.8, 0.2, 5.8, 4000, 2.5),
        _floor_or_ceiling_pts(rng, 5.2, 9.8, 0.2, 5.8, 6000, 0.0),
        _floor_or_ceiling_pts(rng, 5.2, 9.8, 0.2, 5.8, 4000, 2.5),
    ]
    return np.concatenate(parts, axis=0)


def test_detect_rooms_two_room_plan():
    cloud = _two_room_cloud()
    results, warnings = rooms.detect_rooms(cloud, z_bottom=1.0, z_top=1.3)
    assert len(results) == 2
    centres = sorted(r.cx for r in results)
    assert abs(centres[0] - 2.5) < 0.3
    assert abs(centres[1] - 7.5) < 0.3
    for r in results:
        assert 20.0 < r.area_m2 < 32.0
        assert abs(r.floor_z_m - 0.0) < 0.1
        assert abs(r.height_m - 2.5) < 0.1
        assert r.key.startswith("Space_")
    assert results[0].key != results[1].key


def test_detect_rooms_no_points_in_slab_returns_empty_with_warning():
    cloud = _two_room_cloud()
    # A slab far above the building -- no points at all.
    results, warnings = rooms.detect_rooms(cloud, z_bottom=50.0, z_top=50.3)
    assert results == []
    assert any("no points" in w for w in warnings)


def test_detect_rooms_too_small_room_is_skipped():
    rng = np.random.default_rng(2)
    wt = 0.15
    # A single tiny 0.8x0.8 m closet -- below _MIN_ROOM_AREA_M2.
    parts = [
        _wall_pts(rng, -wt, 0.8 + wt, -wt, wt, 3000),
        _wall_pts(rng, -wt, 0.8 + wt, 0.8 - wt, 0.8 + wt, 3000),
        _wall_pts(rng, -wt, wt, -wt, 0.8 + wt, 2000),
        _wall_pts(rng, 0.8 - wt, 0.8 + wt, -wt, 0.8 + wt, 2000),
        _floor_or_ceiling_pts(rng, 0.2, 0.6, 0.2, 0.6, 500, 0.0),
        _floor_or_ceiling_pts(rng, 0.2, 0.6, 0.2, 0.6, 300, 2.5),
    ]
    cloud = np.concatenate(parts, axis=0)
    results, warnings = rooms.detect_rooms(cloud, z_bottom=1.0, z_top=1.3)
    assert results == []
    assert any("too small" in w for w in warnings)
