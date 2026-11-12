"""Rendering pipeline on small synthetic clouds."""

import numpy as np
import pytest

from cloud2section.geometry import define_vertical_plane
from cloud2section.projection import (
    generate_surface, generate_xray, generate_xray_plan_regions, overlay_section_cut,
    generate_xray_streaming, generate_surface_streaming, _paint_cut_pixels,
    render_side_view, render_top_view, _region_mask,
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
    img, u_min, u_max, v_min, v_max, _cell = generate_xray(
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


def test_xray_transparent_mode_uses_density_as_alpha():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, *_ = generate_xray(
        _wall_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, transparent=True,
    )
    assert img.mode == "LA"
    arr = np.asarray(img)
    # dark_background defaults False -> dark (black) ink, for light-
    # background viewing; density is carried by alpha either way.
    assert (arr[..., 0] == 0).all()
    assert arr[..., 1].max() > 0         # wall pixels are opaque...
    assert arr[..., 1].min() == 0        # ...margins are fully transparent


def test_xray_transparent_dark_background_uses_white_ink():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, *_ = generate_xray(
        _wall_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
        transparent=True, dark_background=True,
    )
    assert img.mode == "LA"
    arr = np.asarray(img)
    assert (arr[..., 0] == 255).all()    # white ink, legible on a dark canvas
    assert arr[..., 1].max() > 0
    assert arr[..., 1].min() == 0


def test_xray_opaque_dark_background_inverts_ink_and_paper():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, *_ = generate_xray(
        _wall_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, dark_background=True,
    )
    assert img.mode == "L"
    arr = np.asarray(img)
    assert arr.max() == 255              # densest wall pixels are light ink
    assert arr.min() == 0                # empty margin is dark paper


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


def test_surface_dark_background_fills_empty_pixels_black():
    """dark_background only changes the empty-pixel fallback colour -- real
    captured point colours are never altered (a photo's colour is correct
    on either background)."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    colors = np.full((len(cloud), 3), 200, dtype=np.uint8)
    img, *_ = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.01, w_min=-1.0, w_max=1.0, auto_cell=True,
        dark_background=True,
    )
    assert img.mode == "RGB"
    arr = np.asarray(img)
    assert (arr == 200).all(axis=2).any()   # wall colour untouched
    assert (arr == 0).all(axis=2).any()     # margin is black, not white


def test_surface_transparent_mode_masks_empty_pixels():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    colors = np.full((len(cloud), 3), 200, dtype=np.uint8)
    img, *_ = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, transparent=True,
    )
    assert img.mode == "RGBA"
    arr = np.asarray(img)
    wall_mask = (arr[..., :3] == 200).all(axis=2)
    assert wall_mask.any()
    assert (arr[..., 3][wall_mask] == 255).all()      # wall pixels opaque
    assert (arr[..., 3][~wall_mask] == 0).all()        # margin fully transparent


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
    default size (_DEFAULT_SURFACE_POINT_SIZE, 2px) regardless of `source`."""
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
    img_src, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_uniform, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=None, **kwargs
    )

    assert np.array_equal(np.asarray(img_src), np.asarray(img_uniform))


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
    cloud's footprint -- the other cloud stays at the default size."""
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

    img_auto, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source, **kwargs
    )
    img_override, *_ = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source,
        point_size_overrides={0: 9}, **kwargs
    )

    def filled_count(img):
        return (np.asarray(img) != 255).any(axis=2).sum()

    assert filled_count(img_override) > filled_count(img_auto)


def test_dilate_points_is_depth_aware():
    """Regression test (v0.18.2): a v0.18.0 change briefly made point
    growth order-based instead of depth-based, which let a far point's
    growth overwrite a nearer point's growth at a shared pixel -- reported
    as a real facade rendering as see-through straight through to interior
    rooms, because interior points (usually denser) frequently won coverage
    gaps in the exterior wall regardless of depth. Growing a point's
    footprint must never let it win a pixel already claimed by something
    nearer to the camera (higher w)."""
    from cloud2section.projection import _dilate_points

    depth = np.full((1, 5), -np.inf, dtype=np.float32)
    rgb = np.zeros((1, 5, 3), dtype=np.uint8)
    depth[0, 0] = 0.1; rgb[0, 0] = (200, 0, 0)   # far point (e.g. interior), west
    depth[0, 4] = 1.0; rgb[0, 4] = (50, 0, 0)    # near point (e.g. exterior), east

    out_d, out_c = _dilate_points(depth, rgb, point_size=3)   # half=2

    # Column 2 (the midpoint) is reachable from both points' growth. The
    # nearer (nearer-to-camera, higher w) point must win regardless of loop
    # order.
    assert tuple(out_c[0, 2]) == (50, 0, 0)
    assert out_d[0, 2] == 1.0


def test_dilate_points_uses_disk_above_circle_threshold():
    """Small growth (the anti-pinhole floor, small manual overrides) stays a
    filled square -- unchanged, lowest risk. Large growth (a sparse cloud
    needing a big manual point_size) switches to a disk to soften the blocky
    look without shrinking the coverage radius."""
    from cloud2section.projection import _dilate_points

    n = 21
    depth = np.full((n, n), -np.inf, dtype=np.float32)
    rgb = np.zeros((n, n, 3), dtype=np.uint8)
    depth[n // 2, n // 2] = 1.0
    rgb[n // 2, n // 2] = 100

    out_d, _ = _dilate_points(depth, rgb, point_size=3)   # half=2, at the threshold
    assert (out_d > -np.inf).sum() == 5 * 5          # full square, no corners cut

    out_d, _ = _dilate_points(depth, rgb, point_size=5)   # half=4, above the threshold
    filled = out_d > -np.inf
    assert filled.sum() < 9 * 9                      # corners of the square are excluded
    assert filled[n // 2 - 4, n // 2] and filled[n // 2, n // 2 - 4]   # but the disk extremes are filled


def test_overlay_section_cut_marks_plane_points():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    img, u_min, _, v_min, _, _ = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    out = overlay_section_cut(
        img, cloud, origin, u_hat, v_hat, n_hat,
        u_min, v_min, cell_size=0.05,
    )
    assert (np.asarray(out) == 0).any()          # bold black cut pixels


def test_overlay_section_cut_stays_opaque_on_transparent_image():
    """A cut mark must force full opacity (not just add density) -- an
    overlay that only nudges alpha up would be an easy-to-miss regression."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    img, u_min, _, v_min, _, _ = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, transparent=True,
    )
    before = np.asarray(img)
    out = overlay_section_cut(
        img, cloud, origin, u_hat, v_hat, n_hat,
        u_min, v_min, cell_size=0.05,
    )
    after = np.asarray(out)
    # dark_background defaults False -> both the base render and the mark
    # use black (0) ink, unaffected by each other.
    assert (after[..., 0] == 0).all()
    forced_opaque = (before[..., 1] < 255) & (after[..., 1] == 255)
    assert forced_opaque.any()


def test_overlay_section_cut_uses_white_ink_on_dark_background():
    """The mark's ink follows `dark_background`, not `img.mode` -- a
    transparent render's own ink is no longer always white."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    img, u_min, _, v_min, _, _ = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
        transparent=True, dark_background=True,
    )
    out = overlay_section_cut(
        img, cloud, origin, u_hat, v_hat, n_hat,
        u_min, v_min, cell_size=0.05, dark_background=True,
    )
    after = np.asarray(out)
    assert (after[..., 0] == 255).all()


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


def _chimney_cloud(n=200_000, seed=1):
    """A dense 10 m x 3 m wall plus a sparse chimney: 300 points (0.15% of
    the cloud — far below any percentile threshold) in a thin column that is
    CONNECTED to the wall top, running z = 3..5 at x ≈ 5."""
    rng = np.random.default_rng(seed)
    wall = _wall_cloud(n=n, seed=seed)
    cx = rng.uniform(4.9, 5.1, 300)
    cz = rng.uniform(3.0, 5.0, 300)
    cy = rng.normal(0.0, 0.01, 300)
    return np.vstack([wall, np.column_stack([cx, cy, cz])])


def test_connected_range_keeps_sparse_connected_structure():
    from cloud2section.projection import _connected_range
    z = _chimney_cloud()[:, 2]
    lo, hi = _connected_range(z)
    assert lo <= 0.1
    assert hi >= 4.9          # full chimney kept: no air gap up to z=5


def test_connected_range_trims_isolated_outliers():
    from cloud2section.projection import _connected_range
    z = np.concatenate([_chimney_cloud()[:, 2], [40.0, 41.0]])  # birds far above
    lo, hi = _connected_range(z)
    assert hi < 6.0           # birds sit beyond an air gap -> excluded


def test_xray_bounds_include_sparse_connected_chimney():
    """The percentile clip alone cropped a chimney above a roof (real bug:
    tiny point count treated as outliers); the union with the gap-connected
    extent must keep it."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, u_min, u_max, v_min, v_max, _cell = generate_xray(
        _chimney_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    assert v_max >= 5.0       # chimney top + margin inside the image


def test_side_view_keeps_sparse_connected_chimney():
    # Dense enough that the 99.99th-percentile z clip alone would cut the
    # 300-point chimney around z ≈ 3.7 — the connected extent must keep it.
    cloud = _chimney_cloud(n=2_000_000)
    img, _x0, _x1, _z0, z_hi = render_side_view(cloud, cell_size=0.05)
    assert z_hi >= 5.0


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


def test_streaming_top_view_matches_single_pass_when_no_sampling():
    """With reservoir_cap far above the point count, no file gets subsampled,
    so the streaming (per-file) and single-pass (whole-array) top view must
    render bit-identical images -- this is the guarantee the preview loader
    relies on when splitting a project's clouds into per-file reads."""
    from cloud2section.projection import render_top_view, render_top_view_streaming

    cloud = _wall_cloud(n=20000, seed=2)
    parts = np.array_split(cloud, 4)   # simulate 4 separate scan files

    img_single, *bounds_single = render_top_view(cloud, cell_size=0.05)
    img_stream, *bounds_stream = render_top_view_streaming(
        lambda i: parts[i], list(range(4)), cell_size=0.05
    )
    assert bounds_stream == bounds_single
    assert np.array_equal(np.asarray(img_stream), np.asarray(img_single))


def test_streaming_side_view_bounds_stay_finite_with_outlier():
    """A stray far-away point in one 'file' must not blow up the streamed
    image size, mirroring test_side_view_clips_z_outliers for the
    single-pass path (the streaming path relies on _compute_grid_bounds'
    own percentile/connected-range trim rather than a separate v_clip)."""
    from cloud2section.projection import render_side_view_streaming

    parts = [_wall_cloud(seed=3), np.array([[5.0, 0.0, 500.0]])]  # a bird
    img, *_ = render_side_view_streaming(
        lambda i: parts[i], list(range(2)), cell_size=0.05
    )
    assert img.height < 200


def test_streaming_top_view_merges_across_many_files():
    """Exercise the periodic uniq_parts merge (_STREAM_MERGE_EVERY) with more
    files than the merge threshold, and confirm the result still matches a
    single-pass render of the same merged cloud."""
    from cloud2section import projection
    from cloud2section.projection import render_top_view, render_top_view_streaming

    cloud = _wall_cloud(n=40000, seed=4)
    n_files = 20   # > _STREAM_MERGE_EVERY, forces at least one mid-run merge
    parts = np.array_split(cloud, n_files)
    assert projection._STREAM_MERGE_EVERY < n_files

    img_single, *bounds_single = render_top_view(cloud, cell_size=0.05)
    img_stream, *bounds_stream = render_top_view_streaming(
        lambda i: parts[i], list(range(n_files)), cell_size=0.05
    )
    assert bounds_stream == bounds_single
    assert np.array_equal(np.asarray(img_stream), np.asarray(img_single))


def test_streaming_top_view_empty_files_raises():
    from cloud2section.projection import render_top_view_streaming
    with pytest.raises(ValueError):
        render_top_view_streaming(lambda i: _wall_cloud(), [], cell_size=0.05)


def test_streaming_progress_is_monotonic():
    """progress_cb(done, total) must never go backwards across the whole
    call -- a real regression: pass 1 used to report against `total=n_files`
    while pass 2 reported against `total=2*n_files`, so a caller computing
    done/total saw the fraction shoot up near 1.0 during pass 1, then drop
    back to ~0.5 when pass 2 started."""
    from cloud2section.projection import render_top_view_streaming

    cloud = _wall_cloud(n=8000, seed=5)
    parts = np.array_split(cloud, 4)
    fractions = []

    def _cb(done, total):
        fractions.append(done / total)

    render_top_view_streaming(lambda i: parts[i], list(range(4)),
                               cell_size=0.05, progress_cb=_cb)
    assert fractions == sorted(fractions)
    assert fractions[0] >= 0.0
    assert fractions[-1] <= 1.0


def test_render_top_and_side_streaming_matches_independent_streaming_calls():
    """The combined 2-reads/file function must produce the identical images
    and bounds as calling render_top_view_streaming + render_side_view_streaming
    independently (the 4-reads/file path it replaces as the GUI's preview
    loader's actual call site)."""
    from cloud2section.projection import (
        render_side_view_streaming, render_top_and_side_streaming, render_top_view_streaming,
    )

    cloud = _wall_cloud(n=15000, seed=6)
    parts = np.array_split(cloud, 5)
    load_fn = lambda i: parts[i]
    files = list(range(5))

    top_expected, *top_bounds_expected = render_top_view_streaming(load_fn, files, cell_size=0.05)
    side_expected, *side_bounds_expected = render_side_view_streaming(load_fn, files, cell_size=0.05)

    top_img, top_bounds, side_img, side_bounds = render_top_and_side_streaming(
        load_fn, files, cell_size=0.05
    )

    assert list(top_bounds) == top_bounds_expected
    assert list(side_bounds) == side_bounds_expected
    assert np.array_equal(np.asarray(top_img), np.asarray(top_expected))
    assert np.array_equal(np.asarray(side_img), np.asarray(side_expected))


def test_render_top_and_side_streaming_progress_spans_whole_call():
    from cloud2section.projection import render_top_and_side_streaming

    cloud = _wall_cloud(n=6000, seed=7)
    parts = np.array_split(cloud, 3)
    seen = []
    render_top_and_side_streaming(
        lambda i: parts[i], list(range(3)), cell_size=0.05,
        progress_cb=lambda done, total: seen.append((done, total)),
    )
    assert all(total == 6 for _done, total in seen)   # 2 * n_files, both passes
    assert [d for d, _t in seen] == sorted(d for d, _t in seen)
    assert seen[-1][0] == 6


def test_render_top_and_side_streaming_empty_files_raises():
    from cloud2section.projection import render_top_and_side_streaming
    with pytest.raises(ValueError):
        render_top_and_side_streaming(lambda i: _wall_cloud(), [], cell_size=0.05)


# ── Plan regions (mixed ceiling/floor heights within one floor plan) ────────

def _two_room_cloud(seed=0):
    """Room A: x in [0,5], floor slab z in [0,3]. Room B: x in [5,10], its
    ONLY content sits in z=[3,4] -- invisible under the base plan's [0,3]
    global range unless a region for room B extends it."""
    rng = np.random.default_rng(seed)
    n = 20000
    xa = rng.uniform(0, 5, n); ya = rng.uniform(0, 10, n); za = rng.uniform(0, 3, n)
    xb = rng.uniform(5, 10, n); yb = rng.uniform(0, 10, n); zb = rng.uniform(3, 4, n)
    return np.column_stack([np.r_[xa, xb], np.r_[ya, yb], np.r_[za, zb]])


def test_plan_regions_requires_at_least_one_region():
    with pytest.raises(ValueError, match="at least one region"):
        generate_xray_plan_regions(
            _two_room_cloud(), z_bottom=0.0, z_top=3.0, regions=[],
            cell_size=0.1,
        )


def test_plan_regions_extends_bounds_to_cover_the_region():
    """Room B's points only exist in z=[3,4] -- without its region they'd
    all be excluded, and the computed image bounds would only cover room A
    (x up to ~5, not the full 0-10)."""
    img, u_min, u_max, v_min, v_max, _cell = generate_xray_plan_regions(
        _two_room_cloud(), z_bottom=0.0, z_top=3.0,
        regions=[(5.0, 0.0, 10.0, 10.0, 0.0, 3.0, 4.0)],
        cell_size=0.1, n_voxel_layers=32,
    )
    assert u_max > 9.0   # room B's X extent is included
    assert img.mode == "L"


def test_plan_regions_without_matching_region_excludes_that_area():
    """Baseline sanity check: the SAME cloud without a region for room B
    never sees its points (all outside the global z range), so the
    computed bounds stop well short of the full width."""
    img, u_min, u_max, v_min, v_max, _cell = generate_xray_plan_regions(
        _two_room_cloud(), z_bottom=0.0, z_top=3.0,
        # A region that does NOT extend room B's range -- its points still
        # fail the (now-redundant) z-test, same outcome as no region at all.
        regions=[(5.0, 0.0, 10.0, 10.0, 0.0, 0.0, 3.0)],
        cell_size=0.1, n_voxel_layers=32,
    )
    assert u_max < 6.0   # room B excluded -- bounds stop at room A's edge


def test_plan_regions_no_points_anywhere_raises():
    cloud = np.zeros((0, 3))
    with pytest.raises(ValueError, match="No points found"):
        generate_xray_plan_regions(
            cloud, z_bottom=0.0, z_top=3.0,
            regions=[(0.0, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0)],
            cell_size=0.1,
        )


def test_plan_regions_later_region_wins_on_overlap():
    """Two overlapping regions covering the same rectangle -- the point
    only survives if it passes whichever region comes LAST in the list."""
    rng = np.random.default_rng(1)
    n = 5000
    x = rng.uniform(0, 5, n); y = rng.uniform(0, 5, n); z = np.full(n, 5.0)
    cloud = np.column_stack([x, y, z])
    # First region's range excludes z=5; second (later, wins) includes it.
    img, *_ = generate_xray_plan_regions(
        cloud, z_bottom=0.0, z_top=1.0,
        regions=[
            (0.0, 0.0, 5.0, 5.0, 0.0, 0.0, 1.0),   # z=5 fails this
            (0.0, 0.0, 5.0, 5.0, 0.0, 4.0, 6.0),   # z=5 passes this -- wins
        ],
        cell_size=0.2, n_voxel_layers=16,
    )
    arr = np.asarray(img)
    assert arr.min() < 250   # points rendered -- the later region applied


def test_region_mask_zero_angle_matches_naive_minmax():
    rng = np.random.default_rng(7)
    u = rng.uniform(-2, 12, 5000)
    v = rng.uniform(-2, 12, 5000)
    p1x, p1y, p2x, p2y = 3.0, -1.0, 1.0, 5.0   # NOT pre-sorted
    naive = ((u >= min(p1x, p2x)) & (u <= max(p1x, p2x)) &
             (v >= min(p1y, p2y)) & (v <= max(p1y, p2y)))
    assert np.array_equal(_region_mask(u, v, p1x, p1y, p2x, p2y, 0.0), naive)


def test_region_mask_rotated_45_degrees_diagonal_square():
    """A unit square whose diagonal corners are p1/p2 at 45 degrees --
    the case that degenerates to a zero-width box under naive axis
    min/max (see _region_mask's docstring). Test points are built from the
    rectangle's own local axes (e1, e2) so "inside"/"outside" is exact,
    rather than guessed in world coordinates."""
    p1 = (0.0, -np.sqrt(2))
    p2 = (0.0, np.sqrt(2))
    angle = 45.0
    ca, sa = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    e1, e2 = np.array([ca, sa]), np.array([-sa, ca])
    c = np.array([0.0, 0.0])
    pts = {
        "center": c,
        "just_inside_e1": c + 0.99 * e1,
        "just_outside_e1": c + 1.01 * e1,
        "just_inside_e2": c + 0.99 * e2,
        "just_outside_e2": c + 1.01 * e2,
        "corner_p1": np.array(p1),   # on the boundary exactly
    }
    u = np.array([p[0] for p in pts.values()])
    v = np.array([p[1] for p in pts.values()])
    mask = _region_mask(u, v, p1[0], p1[1], p2[0], p2[1], angle)
    expected = {"center": True, "just_inside_e1": True, "just_outside_e1": False,
                "just_inside_e2": True, "just_outside_e2": False, "corner_p1": True}
    assert dict(zip(pts.keys(), mask.tolist())) == expected


def test_generate_xray_plan_regions_rotated_matches_streaming():
    """A rotated region must give byte-identical output between the
    in-memory and streaming region-render paths -- both now share
    `_region_mask`, but this guards against the two call sites drifting
    apart in how they build/pass the tuple."""
    regions = [(2.5, 5.0, 7.5, 5.0, 30.0, 3.0, 4.0)]
    cloud = _two_room_cloud()
    parts = np.array_split(cloud, 4)

    img_mem, *bounds_mem = generate_xray_plan_regions(
        cloud, z_bottom=0.0, z_top=3.0, regions=regions,
        cell_size=0.1, n_voxel_layers=32, clip_percentile=0.0,
    )
    img_s, *bounds_s, cut_pixels = generate_xray_streaming(
        lambda i: parts[i], list(range(4)),
        np.zeros(3), np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        cell_size=0.1, w_min=0.0, w_max=3.0, n_voxel_layers=32,
        regions=regions, clip_percentile=0.0,
    )
    assert cut_pixels is None
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


# ── generate_xray_streaming ──────────────────────────────────────────────────
# Equivalence tests below pass clip_percentile=0.0 to isolate the per-chunk
# projection/mask/voxel-accumulation logic from the bounds-approximation
# question (exact histogram vs. the in-memory percentile/connected-range
# trim) -- with clip_percentile=0 both paths reduce to plain exact min/max,
# so any pixel difference here would be a real accumulation bug, not a
# bounds-approximation artifact. The bounds approximation itself is verified
# separately, with its own explicit tolerance, by
# test_streaming_bounds_include_sparse_connected_chimney below.

def test_generate_xray_streaming_matches_in_memory_plain_slab():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=20000, seed=3)
    parts = np.array_split(cloud, 5)   # simulate 5 separate scan files/units

    img_mem, *bounds_mem = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    img_s, *bounds_s, cut_pixels = generate_xray_streaming(
        lambda i: parts[i], list(range(5)), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    assert cut_pixels is None   # no cut_half_width given
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_xray_streaming_matches_in_memory_plan_regions():
    regions = [(5.0, 0.0, 10.0, 10.0, 0.0, 3.0, 4.0)]
    cloud = _two_room_cloud()
    parts = np.array_split(cloud, 4)

    img_mem, *bounds_mem = generate_xray_plan_regions(
        cloud, z_bottom=0.0, z_top=3.0, regions=regions,
        cell_size=0.1, n_voxel_layers=32, clip_percentile=0.0,
    )
    img_s, *bounds_s, cut_pixels = generate_xray_streaming(
        lambda i: parts[i], list(range(4)),
        np.zeros(3), np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        cell_size=0.1, w_min=0.0, w_max=3.0, n_voxel_layers=32,
        regions=regions, clip_percentile=0.0,
    )
    assert cut_pixels is None
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_xray_streaming_matches_in_memory_with_cut_overlay():
    """Covers the union-slab subtlety: pass 2 must read the union of the
    xray slab and the cut band, and produce the same painted pixels as
    overlay_section_cut on the same cloud."""
    rng = np.random.default_rng(4)
    n = 30000
    x = rng.uniform(0, 10, n)
    z = rng.uniform(0, 3, n)
    y = rng.uniform(-2.0, 2.0, n)   # depth, wider than the xray slab
    cloud = np.column_stack([x, y, z])
    parts = np.array_split(cloud, 6)

    origin = np.zeros(3)
    u_hat = np.array([1.0, 0.0, 0.0])
    v_hat = np.array([0.0, 0.0, 1.0])
    n_hat = np.array([0.0, 1.0, 0.0])
    w_min, w_max = -0.05, 2.0
    cut_half_width, cut_point_size = 0.05, 3

    img_mem, u_min, u_max, v_min, v_max, _cell = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=w_min, w_max=w_max, clip_percentile=0.0,
    )
    img_mem_cut = overlay_section_cut(
        img_mem, cloud, origin, u_hat, v_hat, n_hat, u_min, v_min, 0.05,
        cut_half_width=cut_half_width, point_size=cut_point_size,
    )

    img_s, su_min, su_max, sv_min, sv_max, _cell_s, cut_pixels = generate_xray_streaming(
        lambda i: parts[i], list(range(6)), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=w_min, w_max=w_max, clip_percentile=0.0,
        cut_half_width=cut_half_width,
    )
    img_s_cut = _paint_cut_pixels(img_s, cut_pixels, img_s.width, cut_point_size, False)

    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))  # base xray, no cut
    assert np.array_equal(np.asarray(img_mem_cut), np.asarray(img_s_cut))  # with cut painted


def test_streaming_bounds_include_sparse_connected_chimney():
    """Gating test for the streaming path's exact-histogram bounds
    (_grid_bounds_from_hist): split across multiple units so the merge
    across units is exercised, and assert agreement with the in-memory
    _connected_range-based result within one _TRIM_BIN_M bin (0.25 m) --
    the streaming histogram anchors bins at an absolute lattice rather than
    at the caller's own min, so exact equality isn't expected, only
    agreement within one bin width. Ships the sparse-connected chimney
    correctly (not silently under-sampled away) or this test fails."""
    from cloud2section.projection import _TRIM_BIN_M

    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _chimney_cloud()
    parts = np.array_split(cloud, 5)

    _img_mem, u_min_mem, u_max_mem, v_min_mem, v_max_mem, _c = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat, cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    _img_s, u_min_s, u_max_s, v_min_s, v_max_s, _cs, _cut = generate_xray_streaming(
        lambda i: parts[i], list(range(5)), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0,
    )
    assert v_max_s >= 5.0   # chimney top + margin included, same as test_xray_bounds_...
    for mem, s in ((u_min_mem, u_min_s), (u_max_mem, u_max_s),
                   (v_min_mem, v_min_s), (v_max_mem, v_max_s)):
        assert abs(mem - s) <= _TRIM_BIN_M


def test_generate_xray_streaming_merge_path_matches_single_pass():
    """More units than _STREAM_MERGE_EVERY (16) so the periodic per-unit
    unique-id merge actually triggers, not just the final merge."""
    from cloud2section.projection import _STREAM_MERGE_EVERY
    assert _STREAM_MERGE_EVERY < 40   # sanity: this split must exceed it

    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=40000, seed=5)
    parts = np.array_split(cloud, 40)

    img_mem, *bounds_mem = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    img_s, *bounds_s, _cut = generate_xray_streaming(
        lambda i: parts[i], list(range(40)), origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_xray_streaming_no_units_raises():
    with pytest.raises(ValueError, match="No cloud units"):
        generate_xray_streaming(
            lambda u: np.zeros((0, 3)), [],
            np.zeros(3), np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]),
            np.array([0.0, 1.0, 0.0]), cell_size=0.05, w_min=-1.0, w_max=1.0,
        )


def test_generate_xray_streaming_no_points_in_slab_raises():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=1000, seed=6)
    with pytest.raises(ValueError, match="No points found in slab"):
        generate_xray_streaming(
            lambda i: cloud, [0], origin, u_hat, v_hat, n_hat,
            cell_size=0.05, w_min=100.0, w_max=101.0,
        )


# ── generate_surface_streaming ───────────────────────────────────────────────

def test_generate_surface_streaming_matches_in_memory_no_overrides():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=20000, seed=7)
    colors = np.full((len(cloud), 3), 180, dtype=np.uint8)
    parts_xyz = np.array_split(cloud, 5)
    parts_rgb = np.array_split(colors, 5)

    img_mem, *bounds_mem, cell_mem = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    img_s, *bounds_s, cell_s, cut_pixels = generate_surface_streaming(
        lambda i: parts_xyz[i], lambda i: (parts_xyz[i], parts_rgb[i]),
        list(range(5)), [0] * 5,
        origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=-1.0, w_max=1.0, clip_percentile=0.0,
    )
    assert cut_pixels is None
    assert cell_mem == pytest.approx(cell_s)
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_surface_streaming_matches_in_memory_with_overrides():
    """Two source clouds, point_size_overrides set, each split into MANY
    small chunks over the same coverage area -- this is what would catch a
    regression to per-chunk dilation (see the hard invariant in
    generate_surface_streaming's docstring): dilating each small chunk
    independently before merging would leave seams a single-shot in-memory
    dilate never has."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    x, z = np.meshgrid(np.arange(0, 10, 0.08), np.arange(0, 3, 0.08))
    a = np.column_stack([x.ravel(), np.zeros(x.size), z.ravel()])
    b = a + np.array([0.0, 0.5, 0.0])
    points = np.vstack([a, b])
    colors = np.vstack([
        np.full((len(a), 3), 80, dtype=np.uint8),
        np.full((len(b), 3), 150, dtype=np.uint8),
    ])
    source = np.concatenate([np.zeros(len(a), dtype=np.uint8), np.ones(len(b), dtype=np.uint8)])
    overrides = {1: 7}   # enlarge cloud b only

    kwargs = dict(cell_size=0.05, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0)
    img_mem, *bounds_mem, cell_mem = generate_surface(
        points, colors, origin, u_hat, v_hat, n_hat, source=source,
        point_size_overrides=overrides, **kwargs
    )

    parts_a = np.array_split(a, 20)
    parts_b = np.array_split(b, 20)
    colors_a = np.array_split(colors[:len(a)], 20)
    colors_b = np.array_split(colors[len(a):], 20)
    xyz_parts = parts_a + parts_b
    rgb_parts = colors_a + colors_b
    units = list(range(40))
    unit_cloud_id = [0] * 20 + [1] * 20

    img_s, *bounds_s, cell_s, cut_pixels = generate_surface_streaming(
        lambda i: xyz_parts[i], lambda i: (xyz_parts[i], rgb_parts[i]),
        units, unit_cloud_id,
        origin, u_hat, v_hat, n_hat,
        point_size_overrides=overrides, **kwargs
    )
    assert cut_pixels is None
    assert cell_mem == pytest.approx(cell_s)
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_surface_streaming_with_cut_overlay():
    rng = np.random.default_rng(8)
    n = 20000
    x = rng.uniform(0, 10, n)
    z = rng.uniform(0, 3, n)
    y = rng.uniform(-2.0, 2.0, n)
    cloud = np.column_stack([x, y, z])
    colors = np.full((n, 3), 90, dtype=np.uint8)
    parts_xyz = np.array_split(cloud, 6)
    parts_rgb = np.array_split(colors, 6)

    origin = np.zeros(3)
    u_hat = np.array([1.0, 0.0, 0.0])
    v_hat = np.array([0.0, 0.0, 1.0])
    n_hat = np.array([0.0, 1.0, 0.0])
    w_min, w_max = -0.05, 2.0
    cut_half_width, cut_point_size = 0.05, 3

    img_mem, u_min, u_max, v_min, v_max, cell_mem = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=w_min, w_max=w_max, clip_percentile=0.0,
    )
    img_mem_cut = overlay_section_cut(
        img_mem, cloud, origin, u_hat, v_hat, n_hat, u_min, v_min, cell_mem,
        cut_half_width=cut_half_width, point_size=cut_point_size,
    )

    img_s, su_min, su_max, sv_min, sv_max, cell_s, cut_pixels = generate_surface_streaming(
        lambda i: parts_xyz[i], lambda i: (parts_xyz[i], parts_rgb[i]),
        list(range(6)), [0] * 6,
        origin, u_hat, v_hat, n_hat,
        cell_size=0.05, w_min=w_min, w_max=w_max, clip_percentile=0.0,
        cut_half_width=cut_half_width,
    )
    img_s_cut = _paint_cut_pixels(img_s, cut_pixels, img_s.width, cut_point_size, False)

    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert np.array_equal(np.asarray(img_mem_cut), np.asarray(img_s_cut))


def test_generate_surface_streaming_auto_cell_matches_in_memory():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    rng = np.random.default_rng(9)
    n = 400   # sparse -- auto_cell must actually coarsen
    x = rng.uniform(0, 10, n)
    z = rng.uniform(0, 3, n)
    y = rng.normal(0.0, 0.01, n)
    cloud = np.column_stack([x, y, z])
    colors = np.full((n, 3), 210, dtype=np.uint8)
    parts_xyz = np.array_split(cloud, 4)
    parts_rgb = np.array_split(colors, 4)

    img_mem, *bounds_mem, cell_mem = generate_surface(
        cloud, colors, origin, u_hat, v_hat, n_hat,
        cell_size=0.005, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0,
    )
    assert cell_mem > 0.005   # actually coarsened -- otherwise this test proves nothing

    img_s, *bounds_s, cell_s, _cut = generate_surface_streaming(
        lambda i: parts_xyz[i], lambda i: (parts_xyz[i], parts_rgb[i]),
        list(range(4)), [0] * 4,
        origin, u_hat, v_hat, n_hat,
        cell_size=0.005, w_min=-1.0, w_max=1.0, auto_cell=True, clip_percentile=0.0,
    )
    assert cell_mem == pytest.approx(cell_s)
    assert np.array_equal(np.asarray(img_mem), np.asarray(img_s))
    assert bounds_mem == pytest.approx(bounds_s, abs=1e-6)


def test_generate_surface_streaming_no_units_raises():
    with pytest.raises(ValueError, match="No cloud units"):
        generate_surface_streaming(
            lambda u: np.zeros((0, 3)), lambda u: (np.zeros((0, 3)), None), [], [],
            np.zeros(3), np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]),
            np.array([0.0, 1.0, 0.0]), cell_size=0.05, w_min=-1.0, w_max=1.0,
        )


def test_generate_surface_streaming_no_points_in_slab_raises():
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=1000, seed=10)
    colors = np.full((len(cloud), 3), 100, dtype=np.uint8)
    with pytest.raises(ValueError, match="No points found in slab"):
        generate_surface_streaming(
            lambda i: cloud, lambda i: (cloud, colors), [0], [0],
            origin, u_hat, v_hat, n_hat,
            cell_size=0.05, w_min=100.0, w_max=101.0,
        )


def test_generate_surface_streaming_requires_contiguous_groups():
    """Grouping only ever holds ONE group's raw accumulator resident (see
    the hard memory invariant in generate_surface_streaming's docstring) --
    this requires unit_cloud_id grouped contiguously per cloud
    (cli._stream_units_by_cloud guarantees this). A caller that violates it
    (interleaved cloud ids) must get a clear error, not silently wrong
    output from a group being flushed and restarted mid-cloud."""
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud(n=2000, seed=11)
    colors = np.full((len(cloud), 3), 100, dtype=np.uint8)
    parts = np.array_split(cloud, 4)
    color_parts = np.array_split(colors, 4)
    unit_cloud_id = [0, 1, 0, 1]   # interleaved -- violates the contract

    with pytest.raises(ValueError, match="contiguously"):
        generate_surface_streaming(
            lambda i: parts[i], lambda i: (parts[i], color_parts[i]),
            list(range(4)), unit_cloud_id,
            origin, u_hat, v_hat, n_hat,
            cell_size=0.05, w_min=-1.0, w_max=1.0,
            point_size_overrides={0: 5, 1: 3},
        )


# ── Grid-limit auto-coarsening (projection.fit_cell_size) ────────────────────
# Real report: a 128 x 92 m floor plan (street scan) at 5 mm hit the
# 400M-cell guard and was silently skipped. It now renders at the smallest
# coarser cell that fits, unless that would be absurdly coarse (frame bug).

def test_fit_cell_size_unchanged_when_grid_fits():
    from cloud2section.projection import fit_cell_size
    assert fit_cell_size(10.0, 3.0, 0.005) == 0.005


def test_fit_cell_size_coarsens_real_plan_extent():
    from cloud2section.projection import _MAX_GRID_CELLS, fit_cell_size
    w, h = 30647 * 0.005, 21992 * 0.005    # the reported EG plan's grid
    c = fit_cell_size(w, h, 0.005)
    assert 0.005 < c <= 0.0070
    assert round(c / 0.0001, 6) == round(c / 0.0001)    # clean 0.1 mm step
    assert np.ceil(w / c) * np.ceil(h / c) <= _MAX_GRID_CELLS


def test_fit_cell_size_still_raises_for_frame_mixup_extent():
    from cloud2section.projection import fit_cell_size
    # LV95-vs-local mixup: an extent in the millions of metres
    with pytest.raises(ValueError, match="Grid too large"):
        fit_cell_size(2_700_000.0, 1_200_000.0, 0.005)


def test_generate_xray_auto_coarsens_and_returns_effective_cell(monkeypatch):
    import cloud2section.projection as proj
    monkeypatch.setattr(proj, "_MAX_GRID_CELLS", 20_000)
    origin, u_hat, v_hat, n_hat, _ = _plane()
    img, u_min, u_max, v_min, v_max, cell = generate_xray(
        _wall_cloud(), origin, u_hat, v_hat, n_hat,
        cell_size=0.02, w_min=-0.5, w_max=0.5,
    )
    assert cell > 0.02
    assert img.width * img.height <= 20_000
    assert img.width == int(np.ceil((u_max - u_min) / cell))
    assert img.height == int(np.ceil((v_max - v_min) / cell))


def test_streaming_matches_in_memory_when_coarsened(monkeypatch):
    import cloud2section.projection as proj
    monkeypatch.setattr(proj, "_MAX_GRID_CELLS", 20_000)
    origin, u_hat, v_hat, n_hat, _ = _plane()
    cloud = _wall_cloud()
    parts = np.array_split(cloud, 3)
    img_mem, *rest_mem = generate_xray(
        cloud, origin, u_hat, v_hat, n_hat,
        cell_size=0.02, w_min=-0.5, w_max=0.5, clip_percentile=0.0,
    )
    img_s, *rest_s, _cut = generate_xray_streaming(
        lambda i: parts[i], list(range(3)), origin, u_hat, v_hat, n_hat,
        cell_size=0.02, w_min=-0.5, w_max=0.5, clip_percentile=0.0,
    )
    assert rest_mem[-1] == rest_s[-1] > 0.02
    assert img_mem.size == img_s.size
