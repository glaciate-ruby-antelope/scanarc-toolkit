"""Dual-path tests: the optional Rust core (`rust/` crate, module c2s_core)
must reproduce the numpy reference implementation in projection.py BIT FOR
BIT. Skipped entirely when c2s_core isn't built (e.g. the Flatpak build, or
a venv without the Rust toolchain) -- see docs/rust-migration.md."""

import numpy as np
import pytest

from cloud2section import projection
from cloud2section.geometry import define_vertical_plane

c2s_core = pytest.importorskip("c2s_core")
if projection._rust is None:  # built, but disabled via CLOUD2SECTION_NO_RUST
    pytest.skip("Rust core disabled", allow_module_level=True)


def _both(u, v, w, u_min, v_min, cell, n_cols, n_rows, layers, w_min, depth):
    args = (u, v, w, u_min, v_min, cell, n_cols, n_rows, layers, w_min, depth)
    ref = projection._xray_accumulate_numpy(*args)
    got = projection._xray_accumulate_rust(*args)
    assert got.dtype == ref.dtype == np.float32
    assert got.shape == ref.shape == (n_rows, n_cols)
    return ref, got


def _random_slab(n, seed=0, extent=(12.0, 7.0), depth=(-0.3, 0.3)):
    rng = np.random.default_rng(seed)
    u = rng.uniform(0.0, extent[0], n).astype(np.float32)
    v = rng.uniform(0.0, extent[1], n).astype(np.float32)
    w = rng.uniform(depth[0], depth[1], n).astype(np.float32)
    return u, v, w


@pytest.mark.parametrize("layers", [1, 7, 64, 65, 100, 128, 200])
def test_random_slab_matches(layers):
    u, v, w = _random_slab(400_000, seed=layers)
    ref, got = _both(u, v, w, -0.5, -0.25, 0.01, 1300, 760, layers, -0.3, 0.6)
    np.testing.assert_array_equal(got, ref)
    if layers > 1:
        assert ref.max() > 1  # the test actually exercises multi-layer cells


def test_many_chunks_match(monkeypatch):
    monkeypatch.setattr(projection, "_chunk_pts", lambda: 9_973)
    u, v, w = _random_slab(200_000, seed=3)
    ref, got = _both(u, v, w, 0.0, 0.0, 0.02, 600, 350, 64, -0.3, 0.6)
    np.testing.assert_array_equal(got, ref)


def test_zero_depth_range_puts_everything_in_layer_zero():
    u, v, w = _random_slab(50_000, seed=4, depth=(0.1, 0.1))
    ref, got = _both(u, v, w, 0.0, 0.0, 0.05, 240, 140, 64, 0.1, 0.0)
    np.testing.assert_array_equal(got, ref)
    assert ref.max() == 1


def test_points_outside_grid_and_casts_out_of_int_range():
    """Outliers beyond the clipped grid, far beyond int32 pixel range, NaN
    -- numpy turns out-of-range/NaN casts into INT_MIN (then clip -> 0),
    the Rust side must do the same rather than saturate."""
    u, v, w = _random_slab(20_000, seed=5)
    extra_u = np.array([-5.0, 50.0, 3e7, -3e7, np.nan, 1e30, 6.0], dtype=np.float32)
    extra_v = np.array([3.0, -9.0, 2.0, 1e30, 1.0, np.nan, -1e30], dtype=np.float32)
    extra_w = np.array([0.0, 5.0, -5.0, np.nan, 1e30, -1e30, 0.29999], dtype=np.float32)
    u = np.concatenate([u, extra_u]); v = np.concatenate([v, extra_v])
    w = np.concatenate([w, extra_w])
    with np.errstate(invalid="ignore"):
        ref, got = _both(u, v, w, 0.0, 0.0, 0.001, 9000, 5000, 64, -0.3, 0.6)
    np.testing.assert_array_equal(got, ref)


def test_facade_depth_matches():
    """Facade slab is (-_INF_DEPTH, 0) = (-10000, 0): huge depth range."""
    u, v, w = _random_slab(100_000, seed=6, depth=(-25.0, 0.0))
    ref, got = _both(u, v, w, 0.0, 0.0, 0.01, 1200, 700, 64, -10_000.0, 10_000.0)
    np.testing.assert_array_equal(got, ref)


def test_generate_xray_image_identical(monkeypatch):
    rng = np.random.default_rng(7)
    n = 300_000
    pts = np.column_stack([
        rng.uniform(-4, 6, n), rng.uniform(-0.6, 0.4, n), rng.uniform(0, 8, n),
    ])
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([-4.0, 0.0], [6.0, 0.0])
    kw = dict(cell_size=0.01, w_min=-0.5, w_max=0.5, n_voxel_layers=64)
    img_rust, *bounds_rust = projection.generate_xray(pts, origin, u_hat, v_hat, n_hat, **kw)
    monkeypatch.setattr(projection, "_rust", None)
    img_np, *bounds_np = projection.generate_xray(pts, origin, u_hat, v_hat, n_hat, **kw)
    assert bounds_rust == bounds_np
    assert img_rust.mode == img_np.mode
    np.testing.assert_array_equal(np.asarray(img_rust), np.asarray(img_np))


def test_bad_arguments_raise():
    with pytest.raises(ValueError):
        c2s_core.XrayAccumulator(0, 10, 64)
    acc = c2s_core.XrayAccumulator(10, 10, 64)
    a = np.zeros(5, dtype=np.float32)
    with pytest.raises(ValueError):
        acc.add_chunk(a, np.zeros(4, dtype=np.float32), None, 0.0, 0.0, 0.1)


# ── Plan regions: per-point depth range ──────────────────────────────────

def _both_ranges(u, v, w, lo, hi, u_min, v_min, cell, n_cols, n_rows, layers):
    args = (u, v, w, lo, hi, u_min, v_min, cell, n_cols, n_rows, layers)
    ref = projection._xray_regions_accumulate_numpy(*args)
    got = projection._xray_regions_accumulate_rust(*args)
    assert got.dtype == ref.dtype == np.float32
    assert got.shape == ref.shape == (n_rows, n_cols)
    return ref, got


@pytest.mark.parametrize("layers", [1, 32, 64, 65, 128])
def test_per_point_ranges_match(layers):
    rng = np.random.default_rng(100 + layers)
    n = 300_000
    u, v, _ = _random_slab(n, seed=layers)
    # three different z-ranges, as if from a plan + two regions
    choice = rng.integers(0, 3, n)
    lo = np.array([0.0, 2.5, -1.0], dtype=np.float32)[choice]
    hi = np.array([3.0, 4.0, 0.7], dtype=np.float32)[choice]
    w = (lo + rng.uniform(0, 1, n).astype(np.float32) * (hi - lo)).astype(np.float32)
    ref, got = _both_ranges(u, v, w, lo, hi, -0.5, -0.25, 0.01, 1300, 760, layers)
    np.testing.assert_array_equal(got, ref)
    if layers > 1:
        assert ref.max() > 1


def test_per_point_ranges_edge_cases(monkeypatch):
    """Zero / negative ranges (np.maximum clamps to 1e-9), NaN in any
    operand (np.maximum propagates NaN), points outside the range, and
    many small chunks."""
    monkeypatch.setattr(projection, "_chunk_pts", lambda: 7_919)
    rng = np.random.default_rng(9)
    u, v, w = _random_slab(60_000, seed=9, depth=(0.0, 3.0))
    lo = np.zeros_like(w)
    hi = np.full_like(w, 3.0)
    k = 2000
    hi[:k] = lo[:k]                      # zero range
    hi[k:2 * k] = lo[k:2 * k] - 1.0      # negative range
    lo[2 * k:2 * k + 50] = np.nan
    hi[2 * k + 50:2 * k + 100] = np.nan
    w[2 * k + 100:2 * k + 150] = np.nan
    w[2 * k + 150:2 * k + 200] += 10.0   # above range -> clipped to top layer
    w[2 * k + 200:2 * k + 250] -= 10.0   # below -> layer 0
    with np.errstate(invalid="ignore"):
        ref, got = _both_ranges(u, v, w, lo, hi, 0.0, 0.0, 0.02, 650, 400, 64)
    np.testing.assert_array_equal(got, ref)


def _two_wing_cloud(n=200_000, seed=11):
    rng = np.random.default_rng(seed)
    return np.column_stack([
        rng.uniform(0, 10, n), rng.uniform(0, 8, n), rng.uniform(-0.5, 5.0, n),
    ])


_REGIONS = [
    (5.0, 0.0, 10.0, 8.0, 0.0, 2.5, 4.5),
    (1.0, 1.0, 4.0, 3.0, 30.0, -0.2, 1.0),   # rotated, overlaps nothing
    (6.0, 2.0, 8.0, 6.0, 0.0, 0.0, 2.0),     # overlaps the first: later wins
]


@pytest.mark.parametrize("transparent", [False, True])
def test_generate_xray_plan_regions_image_identical(monkeypatch, transparent):
    pts = _two_wing_cloud()
    kw = dict(z_bottom=0.0, z_top=2.8, regions=_REGIONS, cell_size=0.01,
              n_voxel_layers=64, transparent=transparent, dark_background=transparent)
    img_rust, *b_rust = projection.generate_xray_plan_regions(pts, **kw)
    monkeypatch.setattr(projection, "_rust", None)
    img_np, *b_np = projection.generate_xray_plan_regions(pts, **kw)
    assert b_rust == b_np
    assert img_rust.mode == img_np.mode
    np.testing.assert_array_equal(np.asarray(img_rust), np.asarray(img_np))


# ── Full-resolution streaming render ─────────────────────────────────────

def _stream_both(monkeypatch, parts, *args, **kw):
    units = list(range(len(parts)))
    got = projection.generate_xray_streaming(lambda i: parts[i], units, *args, **kw)
    monkeypatch.setattr(projection, "_rust", None)
    ref = projection.generate_xray_streaming(lambda i: parts[i], units, *args, **kw)
    monkeypatch.undo()
    assert got[1:6] == ref[1:6]
    np.testing.assert_array_equal(np.asarray(got[0]), np.asarray(ref[0]))
    if ref[6] is None:
        assert got[6] is None
    else:
        np.testing.assert_array_equal(got[6], ref[6])


_PLAN_AXES = (np.zeros(3), np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0]))


def test_streaming_plain_slab_identical(monkeypatch):
    rng = np.random.default_rng(12)
    n = 250_000
    pts = np.column_stack([
        rng.uniform(-4, 6, n), rng.uniform(-0.6, 0.4, n), rng.uniform(0, 8, n),
    ])
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([-4.0, 0.0], [6.0, 0.0])
    _stream_both(monkeypatch, np.array_split(pts, 6), origin, u_hat, v_hat, n_hat,
                 cell_size=0.01, w_min=-0.5, w_max=0.5, cut_half_width=0.02)


def test_streaming_zero_depth_identical(monkeypatch):
    pts = _two_wing_cloud(seed=13)
    pts[:, 2] = 1.0
    _stream_both(monkeypatch, np.array_split(pts, 3), *_PLAN_AXES,
                 cell_size=0.02, w_min=1.0, w_max=1.0)


def test_streaming_plan_regions_identical(monkeypatch):
    pts = _two_wing_cloud(seed=14)
    _stream_both(monkeypatch, np.array_split(pts, 5), *_PLAN_AXES,
                 cell_size=0.01, w_min=0.0, w_max=2.8, regions=_REGIONS)


# ── Thread count ──────────────────────────────────────────────────────────

def test_thread_setting_reaches_accumulator(monkeypatch):
    seen = []
    real = c2s_core.XrayAccumulator
    monkeypatch.setattr(projection._rust, "XrayAccumulator",
                        lambda *a: seen.append(a) or real(*a))
    monkeypatch.setattr(projection, "_rust_threads", 3)
    u, v, w = _random_slab(10_000, seed=15)
    projection._xray_accumulate_rust(u, v, w, 0.0, 0.0, 0.05, 260, 150, 64, -0.3, 0.6)
    assert seen and seen[0][3] == 3


# ── GUI preview streaming (top + side) ───────────────────────────────────

def _preview_cloud(n=150_000, seed=21):
    rng = np.random.default_rng(seed)
    return np.column_stack([
        rng.uniform(-6, 9, n), rng.uniform(-3, 4, n), rng.uniform(-0.5, 7.0, n),
    ])


def _imgs_equal(a, b):
    assert a.mode == b.mode and a.size == b.size
    np.testing.assert_array_equal(np.asarray(a), np.asarray(b))


@pytest.mark.parametrize("n_files", [1, 7])
def test_preview_top_and_side_identical(monkeypatch, n_files):
    monkeypatch.setattr(projection, "_chunk_pts", lambda: 11_003)
    parts = np.array_split(_preview_cloud(), n_files)
    args = (lambda i: parts[i], list(range(n_files)))
    got = projection.render_top_and_side_streaming(*args, cell_size=0.01)
    monkeypatch.setattr(projection, "_rust", None)
    ref = projection.render_top_and_side_streaming(*args, cell_size=0.01)
    _imgs_equal(got[0], ref[0]); _imgs_equal(got[2], ref[2])
    assert got[1] == ref[1] and got[3] == ref[3]


def test_preview_flat_cloud_identical(monkeypatch):
    """Zero depth range on one axis (all z equal) -> layer 0 everywhere."""
    pts = _preview_cloud(seed=22)
    pts[:, 2] = 1.25
    args = (lambda i: pts, [0])
    got = projection.render_top_and_side_streaming(*args, cell_size=0.02)
    monkeypatch.setattr(projection, "_rust", None)
    ref = projection.render_top_and_side_streaming(*args, cell_size=0.02)
    _imgs_equal(got[0], ref[0]); _imgs_equal(got[2], ref[2])


@pytest.mark.parametrize("view", ["render_top_view_streaming", "render_side_view_streaming"])
def test_preview_single_view_identical(monkeypatch, view):
    parts = np.array_split(_preview_cloud(seed=23), 3)
    fn = getattr(projection, view)
    got = fn(lambda i: parts[i], [0, 1, 2], cell_size=0.01)
    monkeypatch.setattr(projection, "_rust", None)
    ref = fn(lambda i: parts[i], [0, 1, 2], cell_size=0.01)
    _imgs_equal(got[0], ref[0])
    assert got[1:] == ref[1:]


def test_preview_empty_accumulation_raises():
    grid = projection._StreamVoxels(10, 10, 64, 0.0, 0.0, 0.1, 0.0, 1.0)
    with pytest.raises(ValueError, match="No points found"):
        grid.image()


# ── Surface mode: depth-buffer rasterize ─────────────────────────────────

def _raster_both(u, v, w, c, u_min, v_min, cell, n_cols, n_rows):
    args = (u, v, w, c, u_min, v_min, cell, n_cols, n_rows)
    ref = projection._rasterize_depth_rgb_numpy(*args)
    got = projection._rasterize_depth_rgb_rust(*args)
    for g, r in zip(got, ref):
        assert g.dtype == r.dtype and g.shape == r.shape
        np.testing.assert_array_equal(g, r)
    # also bit-level for depth (-0.0 vs 0.0, NaN payloads)
    np.testing.assert_array_equal(got[0].view(np.uint32), ref[0].view(np.uint32))
    return ref


@pytest.mark.parametrize("with_color", [True, False])
def test_rasterize_random_matches(with_color):
    rng = np.random.default_rng(31)
    n = 400_000
    u, v, w = _random_slab(n, seed=31, depth=(-3.0, 0.0))
    c = rng.integers(0, 256, (n, 3), dtype=np.uint8) if with_color else None
    ref = _raster_both(u, v, w, c, -0.2, -0.1, 0.01, 1250, 720)
    assert np.isfinite(ref[0]).sum() > 0


def test_rasterize_ties_nan_signed_zero_and_outliers():
    """Many exact-w ties per pixel (lower index must win), +0/-0 (a tie for
    the sort), NaN depths (never beat a real one; NaN-only pixel keeps its
    lowest-index NaN), +/-inf depths, NaN/huge u/v."""
    rng = np.random.default_rng(32)
    n = 120_000
    u = rng.uniform(0, 2, n).astype(np.float32)
    v = rng.uniform(0, 1, n).astype(np.float32)
    w = rng.choice(np.array([-1.0, -0.5, 0.0, -0.0, 0.25], dtype=np.float32), n)
    w[::97] = np.nan
    w[::1013] = np.inf
    w[::1019] = -np.inf
    u[::5003] = np.nan
    v[::7001] = 1e30
    # a pixel holding ONLY NaN-depth points
    u = np.concatenate([u, np.full(4, 50.0, np.float32)])
    v = np.concatenate([v, np.full(4, 50.0, np.float32)])
    w = np.concatenate([w, np.full(4, np.nan, np.float32)])
    c = rng.integers(0, 256, (len(u), 3), dtype=np.uint8)
    with np.errstate(invalid="ignore"):
        _raster_both(u, v, w, c, 0.0, 0.0, 0.05, 1100, 1100)
        _raster_both(u, v, w, None, 0.0, 0.0, 0.05, 1100, 1100)


@pytest.mark.parametrize("overrides", [None, {0: 3, 1: 1}])
def test_generate_surface_image_identical(monkeypatch, overrides):
    rng = np.random.default_rng(33)
    n = 250_000
    pts = np.column_stack([
        rng.uniform(0, 10, n), rng.uniform(0, 2, n), rng.uniform(0, 6, n),
    ])
    col = rng.integers(0, 256, (n, 3), dtype=np.uint8)
    src = rng.integers(0, 2, n).astype(np.uint16)
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([0.0, 0.0], [10.0, 0.0])
    kw = dict(cell_size=0.01, w_min=-10_000.0, w_max=0.0, auto_cell=True,
              source=src, point_size_overrides=overrides)
    img_r, *b_r = projection.generate_surface(pts, col, origin, u_hat, v_hat, n_hat, **kw)
    monkeypatch.setattr(projection, "_rust", None)
    img_n, *b_n = projection.generate_surface(pts, col, origin, u_hat, v_hat, n_hat, **kw)
    assert b_r == b_n
    _imgs_equal(img_r, img_n)


@pytest.mark.parametrize("overrides", [None, {0: 3}])
def test_surface_streaming_identical(monkeypatch, overrides):
    rng = np.random.default_rng(34)
    n = 200_000
    pts = np.column_stack([
        rng.uniform(0, 10, n), rng.uniform(0, 2, n), rng.uniform(0, 6, n),
    ])
    col = rng.integers(0, 256, (n, 3), dtype=np.uint8)
    parts = np.array_split(np.arange(n), 6)
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([0.0, 0.0], [10.0, 0.0])
    args = (lambda i: pts[parts[i]], lambda i: (pts[parts[i]], col[parts[i]]),
            list(range(6)), [0, 0, 0, 1, 1, 1], origin, u_hat, v_hat, n_hat)
    kw = dict(cell_size=0.01, w_min=-10_000.0, w_max=0.0, auto_cell=True,
              point_size_overrides=overrides, cut_half_width=0.02)
    got = projection.generate_surface_streaming(*args, **kw)
    monkeypatch.setattr(projection, "_rust", None)
    ref = projection.generate_surface_streaming(*args, **kw)
    _imgs_equal(got[0], ref[0])
    assert got[1:6] == ref[1:6]
    np.testing.assert_array_equal(got[6], ref[6])


# ── Surface streaming: persistent depth accumulator ──────────────────────

def _numpy_stream_merge(chunks, u_min, v_min, cell, n_cols, n_rows):
    """The numpy streaming merge generate_surface_streaming uses."""
    cur_d = np.full((n_rows, n_cols), -np.inf, dtype=np.float32)
    cur_c = np.zeros((n_rows, n_cols, 3), dtype=np.uint8)
    for u, v, w, c in chunks:
        d, rgb = projection._rasterize_depth_rgb_numpy(u, v, w, c, u_min, v_min, cell, n_cols, n_rows)
        take = d > cur_d
        cur_d[take] = d[take]
        cur_c[take] = rgb[take]
    return cur_d, cur_c


def _native_stream_merge(chunks, u_min, v_min, cell, n_cols, n_rows, acc=None):
    acc = acc or c2s_core.DepthAccumulator(n_cols, n_rows)
    for u, v, w, c in chunks:
        acc.add_chunk(u, v, w, c, u_min, v_min, cell)
    d, rgb = acc.finish()
    return d.reshape(n_rows, n_cols), rgb.reshape(n_rows, n_cols, 3)


def _tricky_chunks(n_chunks, seed, with_color=True):
    """Exact-w ties across AND within chunks, +/-0, NaN (incl. NaN-only
    pixels), +/-inf depths, NaN/huge u,v."""
    rng = np.random.default_rng(seed)
    out = []
    for k in range(n_chunks):
        n = int(rng.integers(1, 30_000))
        u = rng.uniform(0, 2, n).astype(np.float32)
        v = rng.uniform(0, 1, n).astype(np.float32)
        w = rng.choice(np.array([-1.0, -0.5, 0.0, -0.0, 0.25], dtype=np.float32), n)
        w[::53] = np.nan
        w[::401] = np.inf
        w[::409] = -np.inf
        u[::997] = np.nan
        v[::1999] = 1e30
        if k % 3 == 0:   # a far pixel only ever holding NaN / -inf points
            u = np.concatenate([u, np.full(3, 60.0, np.float32)])
            v = np.concatenate([v, np.full(3, 60.0, np.float32)])
            w = np.concatenate([w, np.array([np.nan, -np.inf, np.nan], np.float32)])
        c = rng.integers(0, 256, (len(u), 3), dtype=np.uint8) if with_color else None
        out.append((u, v, w, c))
    return out


@pytest.mark.parametrize("with_color", [True, False])
def test_depth_accumulator_matches_numpy_merge(with_color):
    chunks = _tricky_chunks(9, seed=40, with_color=with_color)
    args = (0.0, 0.0, 0.05, 1300, 1300)
    with np.errstate(invalid="ignore"):
        ref = _numpy_stream_merge(chunks, *args)
        got = _native_stream_merge(chunks, *args)
    np.testing.assert_array_equal(got[0].view(np.uint32), ref[0].view(np.uint32))
    np.testing.assert_array_equal(got[1], ref[1])
    assert np.isneginf(ref[0][int(60 / 0.05), int(60 / 0.05)])   # NaN/-inf-only pixel stays empty


def test_depth_accumulator_index_rebase_keeps_earlier_winner():
    """Force the 32-bit global index to wrap: earlier winners must still
    beat later exact-depth ties after the rebase."""
    acc = c2s_core.DepthAccumulator(4, 1)
    one = lambda val, col, w=0.5: (np.array([val], np.float32), np.zeros(1, np.float32),  # noqa: E731
                                   np.array([w], np.float32), np.array([[col] * 3], np.uint8))
    u, v, w, c = one(0.5, 10)
    acc.add_chunk(u, v, w, c, 0.0, 0.0, 1.0)
    acc._force_index_for_test(2**32 - 3)
    for val, col in [(0.5, 20), (1.5, 30), (1.5, 40)]:
        u, v, w, c = one(val, col)
        acc.add_chunk(u, v, w, c, 0.0, 0.0, 1.0)
    d, rgb = acc.finish()
    assert list(rgb.reshape(4, 3)[:, 0]) == [10, 30, 0, 0]


def test_depth_accumulator_finish_twice_raises():
    acc = c2s_core.DepthAccumulator(2, 2)
    acc.finish()
    with pytest.raises(RuntimeError):
        acc.finish()


# ── Surface mode: depth-aware dilation ───────────────────────────────────

def _sparse_depth_grid(n_rows, n_cols, seed, fill=0.15, tricky=True):
    rng = np.random.default_rng(seed)
    d = np.full((n_rows, n_cols), -np.inf, dtype=np.float32)
    m = rng.random((n_rows, n_cols)) < fill
    d[m] = rng.choice(np.array([-2.0, -1.0, -0.5, 0.0, -0.0, 0.3], np.float32), m.sum())
    if tricky:
        d[rng.random((n_rows, n_cols)) < 0.01] = np.nan
        d[rng.random((n_rows, n_cols)) < 0.005] = np.inf
    c = rng.integers(0, 256, (n_rows, n_cols, 3), dtype=np.uint8)
    return d, c


@pytest.mark.parametrize("point_size", [1, 2, 3, 4, 5, 8])
@pytest.mark.parametrize("shape", [(1, 1), (3, 200), (137, 211)])
def test_dilate_matches(point_size, shape):
    """Square (half <= 2) and disk (half > 2) footprints, exact depth ties,
    +/-0, NaN, +inf, tiny grids smaller than the footprint."""
    d, c = _sparse_depth_grid(*shape, seed=point_size * 1000 + shape[1])
    half = point_size - 1
    if half >= min(shape):
        # The numpy reference mis-slices (negative-index wrap) when the grid
        # is smaller than the footprint -- never the case for a real render.
        # Reference = numpy on a -inf-padded grid (padding never wins), cropped.
        P = half + 1
        dp = np.pad(d, P, constant_values=-np.inf)
        cp = np.pad(c, ((P, P), (P, P), (0, 0)))
        rd, rc = projection._dilate_points_numpy(dp, cp, point_size)
        ref = (rd[P:-P, P:-P], rc[P:-P, P:-P])
    else:
        ref = projection._dilate_points_numpy(d, c, point_size)
    got = projection._dilate_points_rust(d, c, point_size)
    np.testing.assert_array_equal(got[0].view(np.uint32), ref[0].view(np.uint32))
    np.testing.assert_array_equal(got[1], ref[1])


def test_dilate_stays_depth_aware():
    """A near point must win over a far one wherever their footprints meet."""
    d = np.full((1, 7), -np.inf, dtype=np.float32)
    c = np.zeros((1, 7, 3), dtype=np.uint8)
    d[0, 1], c[0, 1] = -5.0, 200   # far (interior)
    d[0, 5], c[0, 5] = -1.0, 50    # near (exterior)
    got_d, got_c = projection._dilate_points_rust(d, c, 4)
    assert got_c[0, 3, 0] == 50 and got_d[0, 3] == -1.0
