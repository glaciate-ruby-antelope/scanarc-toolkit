"""Rendering pipeline on small synthetic clouds."""

import numpy as np
import pytest

from cloud2section.geometry import define_vertical_plane
from cloud2section.projection import (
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
    img, u_min, u_max, v_min, v_max, eff_cell = generate_surface(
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


def test_auto_point_size_fills_sparse_cloud_without_blurring_dense():
    """A sparse cloud merged with a much denser one should render solid using
    its own auto-derived point size, without needing a manual point_size that
    would also blur the dense cloud."""
    origin, u_hat, v_hat, n_hat, _ = _plane()   # +w is at -y

    xd, zd = np.meshgrid(np.arange(0, 10, 0.04), np.arange(0, 3, 0.04))
    dense = np.column_stack([xd.ravel(), np.zeros(xd.size), zd.ravel()])
    xs, zs = np.meshgrid(np.arange(0, 10, 0.3), np.arange(3, 4, 0.3))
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
    img_src, u_min, u_max, v_min, v_max, _ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_uniform, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=None, **kwargs
    )

    def filled_fraction_in_sparse_band(img):
        arr = np.asarray(img)
        h = arr.shape[0]
        row_for_v = lambda v: int((v_max - v) / (v_max - v_min) * h)   # noqa: E731
        r0, r1 = row_for_v(3.85), row_for_v(3.05)   # comfortably inside [3, 4]
        band = arr[r0:r1]
        return (band != 255).any(axis=2).mean()

    assert filled_fraction_in_sparse_band(img_src) > (
        3 * filled_fraction_in_sparse_band(img_uniform)
    )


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
