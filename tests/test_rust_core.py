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
