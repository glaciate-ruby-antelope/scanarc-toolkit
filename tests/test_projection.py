"""Rendering pipeline on small synthetic clouds."""

import numpy as np
import pytest

from cloud2section.geometry import define_vertical_plane
from cloud2section.projection import (
    _close_radius_px, _fill_interior_holes,
    generate_surface, generate_xray, overlay_section_cut,
    render_side_view, render_top_view,
)


def _wall_cloud(n=5000, seed=0):
    """A 10 m x 3 m vertical wall in the plane y=0."""
    rng = np.random.default_rng(seed)
    x = rng.uniform(0, 10, n)
    z = rng.uniform(0, 3, n)
    y = rng.normal(0.0, 0.01, n)
    return np.column_stack([x, y, z])


def _plane():
    return define_vertical_plane([0, 0], [10, 0])


def test_xray_renders_wall():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, u_min, u_max, v_min, v_max = generate_xray(
        _wall_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    assert img.mode == "L"
    # 10% proportional margin per side around the 10 x 3 m extent
    assert u_max - u_min == pytest.approx(12.0, rel=0.05)
    assert v_max - v_min == pytest.approx(3.6, rel=0.05)
    arr = np.asarray(img)
    assert arr.min() < 128       # wall pixels are dark
    assert arr.max() == 255      # margins stay white


def test_xray_empty_slab_raises():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    with pytest.raises(ValueError, match="No points"):
        generate_xray(
            _wall_cloud(), origin, u_hat, v_hat, n_hat,
            cell_size=0.05, w_min=5.0, w_max=6.0,   # slab far from the wall
        )


def test_xray_slab_side_convention():
    """Points at +w (outward/camera side) land in a w_min=0..w_max slab."""
    origin, u_hat, v_hat, n_hat, _ = _plane()   # n_hat = (0, -1, 0)
    outside = _wall_cloud() + np.array([0.0, -0.5, 0.0])   # 0.5 m toward camera
    img, *_ = generate_xray(
        outside, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=0.0, w_max=1.0,
    )
    assert np.asarray(img).min() < 128
    with pytest.raises(ValueError):
        generate_xray(
            outside, origin, u_hat, v_hat, n_hat,
            cell_size=0.05, w_min=-1.0, w_max=0.0,   # behind the plane: empty
        )


def test_surface_renders_rgb_and_reports_cell_size():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    colors = np.full((len(cloud), 3), 200, dtype=np.uint8)
    img, u_min, u_max, v_min, v_max, eff_cell, _auto = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.01, w_min=-1.0, w_max=1.0, auto_cell=True,
    )
    assert img.mode == "RGB"
    assert eff_cell >= 0.01                      # auto_cell only coarsens
    arr = np.asarray(img)
    # Wall colour must appear; the margin stays white.
    assert (arr == 200).all(axis=2).any()
    assert (arr == 255).all(axis=2).any()


def test_surface_depth_buffer_keeps_frontmost():
    """Two parallel walls on identical (u, v) grids: the outer one wins."""
    origin, u_hat, v_hat, n_hat, _ = _plane()   # +w is at -y
    x, z = np.meshgrid(np.arange(0, 10, 0.04), np.arange(0, 3, 0.04))
    far = np.column_stack([x.ravel(), np.zeros(x.size), z.ravel()])   # w = 0
    near = far + np.array([0.0, -1.0, 0.0])                           # w = +1
    cloud = np.vstack([near, far])
    colors = np.vstack([
        np.full((len(near), 3), 50, dtype=np.uint8),
        np.full((len(far), 3), 220, dtype=np.uint8),
    ])
    img, *_ = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=2.0,
    )
    arr = np.asarray(img)
    assert (arr == 50).all(axis=2).sum() > 100   # near wall dominates
    assert (arr == 220).all(axis=2).sum() == 0   # far wall never shows through


def test_no_overrides_renders_every_cloud_at_default_size():
    """Absent any point_size_overrides, a merged dense+sparse render must be
    pixel-identical whether or not `source` is supplied -- there is no more
    automatic per-cloud density-based sizing; every cloud renders at the
    default splat size (_DEFAULT_SURFACE_POINT_SIZE, 2px as of v0.16.0) by
    default, and `auto_sizes` reports that same value for each of them."""
    origin, u_hat, v_hat, n_hat, _ = _plane()   # +w is at -y

    xd, zd = np.meshgrid(np.arange(0, 10, 0.01), np.arange(0, 3, 0.01))
    dense = np.column_stack([xd.ravel(), np.zeros(xd.size), zd.ravel()])
    xs, zs = np.meshgrid(np.arange(0, 10, 0.5), np.arange(3, 4, 0.5))
    sparse = np.column_stack([xs.ravel(), np.zeros(xs.size), zs.ravel()])

    points = np.vstack([dense, sparse])
    colors = np.vstack([
        np.full((len(dense), 3), 80, dtype=np.uint8),
        np.full((len(sparse), 3), 200, dtype=np.uint8),
    ])
    source = np.concatenate([
        np.zeros(len(dense), dtype=np.uint8), np.ones(len(sparse), dtype=np.uint8),
    ])

    kwargs = dict(
        cell_size=0.005, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0,
    )
    img_src, *_, auto_sizes = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_uniform, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=None, **kwargs
    )

    assert np.array_equal(np.asarray(img_src), np.asarray(img_uniform))
    from cloud2section.projection import _DEFAULT_SURFACE_POINT_SIZE
    assert auto_sizes == {0: _DEFAULT_SURFACE_POINT_SIZE, 1: _DEFAULT_SURFACE_POINT_SIZE}


def test_explicit_point_size_bypasses_per_cloud_auto():
    """An explicit non-default point_size is a deliberate uniform override --
    it must render identically whether or not `source` is supplied."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    x, z = np.meshgrid(np.arange(0, 10, 0.04), np.arange(0, 3, 0.04))
    a = np.column_stack([x.ravel(), np.zeros(x.size), z.ravel()])
    b = a + np.array([0.0, 0.5, 0.0])
    points = np.vstack([a, b])
    colors = np.vstack([
        np.full((len(a), 3), 80, dtype=np.uint8),
        np.full((len(b), 3), 150, dtype=np.uint8),
    ])
    source = np.concatenate([np.zeros(len(a), dtype=np.uint8), np.ones(len(b), dtype=np.uint8)])

    kwargs = dict(cell_size=0.05, w_min=-1.0, w_max=1.0, point_size=2)
    img_src, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_none, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=None, **kwargs
    )
    assert np.array_equal(np.asarray(img_src), np.asarray(img_none))


def test_point_size_override_enlarges_one_cloud_only():
    """A manual per-cloud override (`point_size_overrides`) enlarges only that
    cloud's splat -- the other cloud's own auto-derived size is untouched, and
    the reported `auto_sizes` still shows what auto would have given the
    overridden cloud (not the override itself)."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    x, z = np.meshgrid(np.arange(0, 10, 0.04), np.arange(0, 3, 0.04))
    a = np.column_stack([x.ravel(), np.zeros(x.size), z.ravel()])
    b = a + np.array([0.0, 0.5, 0.0])
    points = np.vstack([a, b])
    colors = np.vstack([
        np.full((len(a), 3), 80, dtype=np.uint8),
        np.full((len(b), 3), 150, dtype=np.uint8),
    ])
    source = np.concatenate([np.zeros(len(a), dtype=np.uint8), np.ones(len(b), dtype=np.uint8)])
    kwargs = dict(cell_size=0.05, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0)

    img_auto, *_, auto_plain = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_override, *_, auto_override = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source,
        point_size_overrides={0: 9}, **kwargs
    )

    # Overriding cloud 0 doesn't change what auto would have reported for it
    # (or for the untouched cloud 1).
    assert auto_override == auto_plain

    def filled_count(img):
        return (np.asarray(img) != 255).any(axis=2).sum()

    assert filled_count(img_override) > filled_count(img_auto)


def test_uniform_point_size_reports_no_auto_sizes():
    """The explicit-uniform-override branch never runs the per-cloud path, so
    it reports no auto sizes at all."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=500, seed=2)
    colors = np.full((len(cloud), 3), 120, dtype=np.uint8)
    *_, auto_sizes = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, point_size=2,
    )
    assert auto_sizes == {}


def test_single_cloud_surface_has_no_interior_pinholes():
    """A single dense, well-covered cloud renders every point at its true,
    un-inflated size (`size_i == 1`, a no-op in `_depth_aware_splat` -- points
    are never force-splatted just to guarantee solidity). Real-world coverage
    gaps (grazing angles, sensor noise) must still not read as see-through:
    that job belongs entirely to `_fill_interior_holes`'s morphological
    closing, which reclassifies narrow gaps as interior without enlarging any
    point."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=3000, seed=1)
    colors = np.full((len(cloud), 3), 150, dtype=np.uint8)
    img, *_ = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.02, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0,
    )
    arr = np.asarray(img)
    h, w = arr.shape[:2]
    # Stay well clear of the 10% margin band on every side.
    interior = arr[int(h * 0.2):int(h * 0.8), int(w * 0.2):int(w * 0.8)]
    assert (interior == 255).all(axis=2).mean() < 0.01


def test_close_radius_matches_old_fixed_value_at_default_cell_size():
    """5 mm/px was the project default when the closing radius was a fixed
    1 px; the new resolution-aware version must reproduce that exact value
    so existing default-cell-size projects render identically."""
    assert _close_radius_px(0.005) == 1


def test_close_radius_floors_at_one_for_coarse_grids():
    """A sparse-cloud auto-coarsened grid (e.g. ~18 mm/px, a real value seen
    on a photogrammetry roof) must not shrink below the old constant -- only
    finer-than-default grids should ever grow the radius."""
    assert _close_radius_px(0.018) == 1
    assert _close_radius_px(0.10) == 1


def test_close_radius_grows_for_finer_grids():
    """At 2 mm/px the real-world gap a 1 px closing radius bridges shrinks
    from 10 mm to 4 mm -- exactly the regression reported when cell_size
    dropped from 5 mm to 2 mm (previously-solid grazing-angle surfaces
    started showing interior gaps as exterior/see-through). The radius must
    grow so the bridged real-world distance stays close to constant."""
    r = _close_radius_px(0.002)
    assert r > 1
    # Bridged distance (2*r*cell_size) should land near the 10 mm target,
    # not regress toward the 4 mm a fixed 1 px radius would give.
    assert 2 * r * 0.002 >= 0.006


def test_larger_close_radius_bridges_a_wider_gap():
    """A full-height, 5-pixel-wide vertical gap between two filled blocks
    reaches the image border by construction, so without enough closing
    radius it's (correctly) classified as exterior background and left
    white. Once the radius is large enough to bridge the 5 px channel, it's
    reclassified as an interior hole and filled -- confirms
    _fill_interior_holes actually uses the passed-in radius, not a
    hardcoded one."""
    n = 21
    depth = np.full((n, n), -np.inf, dtype=np.float32)
    rgb = np.zeros((n, n, 3), dtype=np.uint8)
    depth[:, :8] = 1.0; rgb[:, :8] = 100          # filled left block, all rows
    depth[:, 13:] = 1.0; rgb[:, 13:] = 200        # filled right block, all rows
    # columns 8..12 (5 px wide) are empty at every row -> a channel from the
    # top border straight through to the bottom border.

    d1 = depth.copy()
    _fill_interior_holes(d1, rgb.copy(), close_radius=1)
    assert d1[10, 10] == -np.inf                  # 2*1=2 px < 5 px gap: stays exterior

    d3 = depth.copy()
    _fill_interior_holes(d3, rgb.copy(), close_radius=3)
    assert d3[10, 10] > -np.inf                   # 2*3=6 px >= 5 px gap: now bridged


def test_depth_aware_splat_uses_disk_above_circle_threshold():
    """Small splats (the anti-pinhole floor, small manual overrides) stay a
    filled square -- unchanged, lowest risk. Large auto-derived splats (a
    sparse cloud sharing a grid with a much denser one) switch to a disk to
    soften the blocky look without shrinking the coverage radius."""
    from cloud2section.projection import _depth_aware_splat

    n = 21
    depth = np.full((n, n), -np.inf, dtype=np.float32)
    rgb = np.zeros((n, n, 3), dtype=np.uint8)
    depth[n // 2, n // 2] = 1.0
    rgb[n // 2, n // 2] = 100

    out_d, _ = _depth_aware_splat(depth, rgb, point_size=3)   # half=2, at the threshold
    assert (out_d > -np.inf).sum() == 5 * 5          # full square, no corners cut

    out_d, _ = _depth_aware_splat(depth, rgb, point_size=5)   # half=4, above the threshold
    filled = out_d > -np.inf
    assert filled.sum() < 9 * 9                      # corners of the square are excluded
    assert filled[n // 2 - 4, n // 2] and filled[n // 2, n // 2 - 4]   # but the disk extremes are filled


def test_overlay_section_cut_marks_plane_points():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    img, u_min, _, v_min, _ = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    out = overlay_section_cut(
        img, cloud, origin, u_hat, v_hat, n_hat,
        u_min, v_min, cell_size=0.05,
    )
    assert (np.asarray(out) == 0).any()          # bold black cut pixels


def test_top_and_side_views_smoke():
    cloud = _wall_cloud()
    for render in (render_top_view, render_side_view):
        img, *_bounds = render(cloud, cell_size=0.05)
        assert img.width > 0 and img.height > 0


def test_side_view_clips_z_outliers():
    cloud = np.vstack([_wall_cloud(), [[5.0, 0.0, 500.0]]])   # one bird at z=500
    img, *_ = render_side_view(cloud, cell_size=0.05)
    # Without the v_clip the image would be ~10000 px tall (500 m span).
    assert img.height < 200


def test_chunked_pipeline_matches_single_pass(monkeypatch):
    """Tiny chunks must produce bit-identical images to one big chunk."""
    from cloud2section import projection

    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=20000)
    colors = (np.abs(cloud[:, [0, 2, 0]]) * 20).astype(np.uint8)

    def render_both(fn, **kw):
        monkeypatch.setattr(projection, "_chunk_pts", lambda: 10**9)
        single = fn(cloud, **kw)
        monkeypatch.setattr(projection, "_chunk_pts", lambda: 777)  # ~26 chunks
        chunked = fn(cloud, **kw)
        return single, chunked

    plane_kw = dict(origin=origin, u_hat=u_hat, v_hat=v_hat, n_hat=n_hat,
                    cell_size=0.05, w_min=-1.0, w_max=1.0)
    single, chunked = render_both(generate_xray, **plane_kw)
    assert np.array_equal(np.asarray(single[0]), np.asarray(chunked[0]))
    assert single[1:] == chunked[1:]

    single, chunked = render_both(
        lambda pts, **kw: generate_surface(pts, colors, **kw), **plane_kw)
    assert np.array_equal(np.asarray(single[0]), np.asarray(chunked[0]))
    assert single[1:] == chunked[1:]


def test_chunk_pts_is_bounded():
    from cloud2section.projection import _MAX_CHUNK_PTS, _MIN_CHUNK_PTS, _chunk_pts
    assert _MIN_CHUNK_PTS <= _chunk_pts() <= _MAX_CHUNK_PTS
