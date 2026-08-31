"""Voxel-grid point-cloud cleaning: the four signals, robust statistics,
readers (E57/LAS), and the on-disk cache."""

import json

import numpy as np
import pytest

from cloud2section import cloud_clean as cc


def _plane_cloud(rng, n=50000, span=5.0):
    xy = rng.uniform(0, span, (n, 2))
    z = rng.normal(0.0, 0.005, n)
    return np.column_stack([xy[:, 0], xy[:, 1], z])


# ── Robust statistics ──────────────────────────────────────────────────────

def test_mad_low_outlier_mask_flags_only_low_values():
    rng = np.random.default_rng(42)
    # Natural spread in the bulk (density-like counts), not degenerate
    # identical values -- MAD needs real variance in the bulk to be
    # nonzero, same as the point-density values it's actually used on.
    bulk = rng.normal(50.0, 5.0, 1000)
    x = np.concatenate([bulk, [1.0, 2.0, 500.0]])
    mask = cc._mad_low_outlier_mask(x, k=3.5)
    assert mask[-3] and mask[-2]          # low values flagged
    assert not mask[-1]                    # a HIGH value is never flagged here
    assert mask[:1000].sum() < 5           # near-zero false positives in the bulk


def test_mad_low_outlier_mask_zero_mad_flags_nothing():
    x = np.full(100, 5.0)   # zero variance -> zero MAD
    assert not cc._mad_low_outlier_mask(x, k=3.5).any()


# ── Voxel grid primitives ──────────────────────────────────────────────────

def test_box_sum_3d_counts_neighbors_correctly():
    grid = np.zeros((5, 5, 5))
    grid[2, 2, 2] = 1.0
    summed = cc._box_sum_3d(grid, radius=1)
    # the centre voxel's 3x3x3 neighborhood (27 cells) should all see the 1
    # point at (2,2,2); everything else stays 0.
    assert summed[2, 2, 2] == 1.0
    assert summed[1, 2, 2] == 1.0
    assert summed[3, 3, 3] == 1.0
    assert summed[0, 0, 0] == 0.0
    assert summed.sum() == 27.0


def test_auto_voxel_size_doubles_when_over_budget():
    rng = np.random.default_rng(0)
    xyz = rng.uniform(0, 100, (1000, 3))
    size, mins, dims = cc._auto_voxel_size(xyz, base_size=0.01, max_voxels=1000)
    n_vox = int(dims[0]) * int(dims[1]) * int(dims[2])
    assert n_vox <= 1000
    assert size > 0.01   # had to coarsen from the base size


def test_max_clean_voxels_bounds_a_wide_sparse_station():
    """Regression test for a real crash: a spatially WIDE station (a long
    hallway/courtyard shape) with an entirely ORDINARY point count built a
    134.6M-voxel grid under the old 200M cap -- 1.08 GB for a single
    float64 array, with several such grids built during cleaning, enough by
    itself to exceed the whole per-job RAM budget on a 350-station batch
    and OOM-kill the app. Uses the REAL default `_MAX_CLEAN_VOXELS` (not a
    test-local override) so raising the cap back up without reconsidering
    this would be caught here."""
    rng = np.random.default_rng(11)
    n = 200_000   # small point count on purpose -- the bug is extent-driven
    x = rng.uniform(0, 60.0, n)     # matches the real station's ~60 x 36 x 8 m
    y = rng.uniform(0, 36.0, n)
    z = rng.uniform(0, 8.0, n)
    xyz = np.column_stack([x, y, z])

    vm = cc._voxel_setup(xyz, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    bytes_per_grid_array = vm.n_vox * 8
    assert bytes_per_grid_array < 300_000_000   # well under 300 MB/array
    assert vm.size > cc._CLEAN_VOXEL_SIZE_M     # had to coarsen from 0.05 m


def test_max_clean_voxels_default_is_conservative():
    """A hard ceiling on the constant itself, independent of any specific
    station shape -- guards against silently raising it back toward the old
    200M (1.6 GB/array) value without re-deriving _RAM_GB_PER_JOB_CLEAN."""
    assert cc._MAX_CLEAN_VOXELS <= 25_000_000


# ── Signal 1: general density outlier ──────────────────────────────────────

def test_general_signal_flags_sparse_scatter_not_the_surface():
    rng = np.random.default_rng(1)
    plane = _plane_cloud(rng)
    scatter = rng.uniform(-2, 7, (200, 3))
    xyz = np.concatenate([plane, scatter])
    result = cc.clean_cloud(cc.RawScanData(xyz=xyz))
    removed_scatter = (~result.keep_mask[-200:]).sum()
    removed_plane = (~result.keep_mask[:len(plane)]).sum()
    assert removed_scatter / 200 > 0.9          # high recall on planted noise
    assert removed_plane / len(plane) < 0.02    # low false-positive rate


def test_general_signal_log_transform_survives_wide_legitimate_spread():
    """Direct regression for a real bug found by testing against an actual
    building scan, not just synthetic data: real point density varies
    MULTIPLICATIVELY across a surface (distance-squared falloff, angle of
    incidence, reflectivity) even for entirely valid points -- confirmed on
    a real 4.5M-point room-scale crop (density median 1342 / MAD 794),
    where a raw-density MAD threshold at k=3.5 goes far below zero and the
    general signal never flags a single point, on real, densely-scanned
    data. Reproduced directly at the statistics level: a log-uniform
    "legitimate" density population spanning a ~33x range (comparable to
    the real data's spread) defeats a raw-density MAD (pushes the threshold
    below zero) but not a log-density one -- which is exactly the fix
    `clean_cloud` applies (see its own comment at the `_mad_low_outlier_mask`
    call site). Log-NORMAL, not log-uniform: real density data is peaked
    around a typical value with a heavy tail, not spread perfectly evenly --
    a log-uniform population (no dominant mode at all) is an artificially
    adversarial case even for the fix."""
    rng = np.random.default_rng(0)
    legit_density = np.exp(rng.normal(np.log(300), 0.9, 5000))
    noise_density = rng.uniform(1, 3, 50)   # genuinely near-zero, isolated points
    density = np.concatenate([legit_density, noise_density])

    raw_mask = cc._mad_low_outlier_mask(density, cc._MAD_K)
    log_mask = cc._mad_low_outlier_mask(np.log(density), cc._MAD_K)

    # The bug: raw-density MAD is too wide to ever flag the noise.
    assert raw_mask[-50:].sum() == 0
    # The fix: log-density MAD correctly separates it, with few false positives.
    assert log_mask[-50:].sum() / 50 > 0.8
    assert log_mask[:5000].sum() / 5000 < 0.05


def test_clean_cloud_empty_input():
    result = cc.clean_cloud(cc.RawScanData(xyz=np.empty((0, 3))))
    assert result.keep_mask.shape == (0,)
    assert result.stats["n_total"] == 0


def test_clean_cloud_xyz_only_runs_baseline_and_nothing_else():
    """Graceful degradation: no intensity/normals/row-col -> only the
    general signal can ever fire."""
    rng = np.random.default_rng(2)
    xyz = _plane_cloud(rng, n=5000)
    result = cc.clean_cloud(cc.RawScanData(xyz=xyz))
    assert result.stats["n_normal"] == 0
    assert result.stats["n_intensity"] == 0
    assert result.stats["n_rangejump"] == 0


# ── Signal 2: normal-consistency ───────────────────────────────────────────

def test_normal_consistency_flags_incoherent_patch():
    rng = np.random.default_rng(3)
    plane = _plane_cloud(rng)
    plane_normals = np.tile([0.0, 0.0, 1.0], (len(plane), 1))

    patch_xyz = np.column_stack([
        rng.uniform(2, 2.3, 500), rng.uniform(2, 2.3, 500), rng.uniform(-0.02, 0.02, 500),
    ])
    patch_normals = rng.normal(0, 1, (500, 3))
    patch_normals /= np.linalg.norm(patch_normals, axis=1, keepdims=True)

    xyz = np.concatenate([plane, patch_xyz])
    normals = np.concatenate([plane_normals, patch_normals])
    result = cc.clean_cloud(cc.RawScanData(xyz=xyz, normals=normals))

    removed_patch = (~result.keep_mask[-500:]).sum()
    removed_plane = (~result.keep_mask[:len(plane)]).sum()
    assert removed_patch / 500 > 0.9
    assert removed_plane / len(plane) < 0.02
    assert result.stats["n_normal"] > 0


def test_normal_consistency_silent_on_coherent_surface():
    rng = np.random.default_rng(4)
    plane = _plane_cloud(rng, n=20000)
    normals = np.tile([0.0, 0.0, 1.0], (len(plane), 1))
    vm = cc._voxel_setup(plane, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    mask = cc.normal_consistency_mask(vm, normals)
    assert mask.mean() < 0.01


def test_normal_consistency_ignores_invalid_normals_in_the_mean():
    """A point whose own normal failed to compute (all-zero, a real,
    common case) must not, by its mere presence in the neighborhood, drag
    down the local mean's coherence for its VALID neighbors -- the
    denominator must be the count of valid normals, not the raw point
    count (see normal_consistency_mask's docstring)."""
    rng = np.random.default_rng(9)
    plane = _plane_cloud(rng, n=20000)
    normals = np.tile([0.0, 0.0, 1.0], (len(plane), 1))
    # Zero out a large, spatially uniform fraction of normals -- same shape
    # as a real scan's "normal computation failed here" points.
    zeroed = rng.random(len(plane)) < 0.5
    normals[zeroed] = 0.0

    vm = cc._voxel_setup(plane, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    mask = cc.normal_consistency_mask(vm, normals)
    # The valid (non-zero) normals are still perfectly coherent -- diluting
    # the local mean's denominator with the invalid ones must not flag them.
    assert mask[~zeroed].mean() < 0.01
    # A point with no own normal never fires the angle-deviation branch
    # (own_valid is False) and its neighborhood still has plenty of valid
    # data (~50%), so it isn't flagged either.
    assert mask[zeroed].mean() < 0.01


def test_normal_consistency_neighborhood_with_no_valid_normals_not_flagged():
    """A neighborhood with ZERO valid normals carries no directional
    information at all -- it must not be flagged purely for lack of data
    (that's a different failure mode than genuine disagreement)."""
    rng = np.random.default_rng(10)
    plane = _plane_cloud(rng, n=5000)
    normals = np.zeros((len(plane), 3))   # every normal failed to compute
    vm = cc._voxel_setup(plane, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    mask = cc.normal_consistency_mask(vm, normals)
    assert mask.sum() == 0


# ── Signal 3: intensity anomaly + isolation ────────────────────────────────

def test_intensity_signal_flags_strong_anomaly_even_when_dense():
    """A whole coherent cluster of strongly anomalous intensity (e.g. a
    mirror/glass-reflection cluster) must be flagged even though it is
    dense, not isolated -- the self-cancellation bug this signal used to
    have (see intensity_anomaly_mask's docstring)."""
    rng = np.random.default_rng(5)
    plane = _plane_cloud(rng)
    intensity_plane = rng.normal(100, 5, len(plane))

    # Dense cluster, STRONGLY anomalous intensity -> flagged unconditionally.
    dense_xyz = np.column_stack([
        rng.uniform(2, 2.2, 2000), rng.uniform(2, 2.2, 2000), rng.uniform(-0.01, 0.01, 2000),
    ])
    dense_intensity = np.full(2000, 250.0)

    # Isolated cluster, only WEAKLY anomalous (between the isolated and the
    # strong threshold) -> flagged via the weak+isolated tier.
    ghost_xyz = np.column_stack([
        rng.uniform(8, 8.5, 30), rng.uniform(8, 8.5, 30), rng.uniform(1, 1.5, 30),
    ])
    ghost_intensity = np.full(30, 112.5)

    xyz = np.concatenate([plane, dense_xyz, ghost_xyz])
    intensity = np.concatenate([intensity_plane, dense_intensity, ghost_intensity])
    vm = cc._voxel_setup(xyz, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    density = cc._point_density(vm)
    mask = cc.intensity_anomaly_mask(vm, density, intensity)

    n_plane, n_dense, n_ghost = len(plane), 2000, 30
    assert mask[n_plane:n_plane + n_dense].sum() == n_dense
    assert mask[-n_ghost:].sum() == n_ghost


def test_intensity_signal_moderate_dense_anomaly_not_flagged():
    """A dense cluster that is only MODERATELY anomalous (below the strong,
    unconditional bar) and not isolated must still be left alone -- the
    isolated tier exists for small/sparse clusters, not as a blanket
    lower bar for dense ones."""
    rng = np.random.default_rng(7)
    plane = _plane_cloud(rng)
    intensity_plane = rng.normal(100, 5, len(plane))

    dense_xyz = np.column_stack([
        rng.uniform(2, 2.2, 2000), rng.uniform(2, 2.2, 2000), rng.uniform(-0.01, 0.01, 2000),
    ])
    dense_intensity = np.full(2000, 112.5)   # between the isolated and strong thresholds

    xyz = np.concatenate([plane, dense_xyz])
    intensity = np.concatenate([intensity_plane, dense_intensity])
    vm = cc._voxel_setup(xyz, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    density = cc._point_density(vm)
    mask = cc.intensity_anomaly_mask(vm, density, intensity)

    n_plane = len(plane)
    assert mask[n_plane:].sum() == 0


def test_intensity_signal_disabled_when_all_zero():
    rng = np.random.default_rng(6)
    xyz = _plane_cloud(rng, n=1000)
    vm = cc._voxel_setup(xyz, cc._CLEAN_VOXEL_SIZE_M, cc._MAX_CLEAN_VOXELS)
    density = cc._point_density(vm)
    assert cc.intensity_anomaly_mask(vm, density, np.zeros(1000)) is None


# ── Signal 4: row/column range-discontinuity ───────────────────────────────

def test_range_jump_flags_injected_discontinuity():
    n_rows, n_cols = 60, 60
    row, col = np.meshgrid(np.arange(n_rows), np.arange(n_cols), indexing="ij")
    row, col = row.ravel().astype(np.int32), col.ravel().astype(np.int32)
    range_ = np.full(len(row), 5.0, dtype=np.float32)
    jump = (row >= 25) & (row < 30) & (col >= 25) & (col < 30)
    range_[jump] = 1.0   # 4 m jump, well past _RANGE_JUMP_M

    mask = cc.range_jump_mask(row, col, range_)
    assert mask[jump].mean() > 0.5           # most of the injected region is flagged
    far = ~jump & ((row < 15) | (row > 40))  # far from the jump, no discontinuity nearby
    assert mask[far].sum() == 0


def test_range_jump_silent_on_smooth_surface():
    n_rows, n_cols = 40, 40
    row, col = np.meshgrid(np.arange(n_rows), np.arange(n_cols), indexing="ij")
    row, col = row.ravel().astype(np.int32), col.ravel().astype(np.int32)
    range_ = (5.0 + 0.001 * row).astype(np.float32)   # tiny smooth gradient, no jumps
    mask = cc.range_jump_mask(row, col, range_)
    assert mask.sum() == 0


# ── Guardrail ────────────────────────────────────────────────────────────

def test_max_removed_frac_guardrail_warns_not_raises(monkeypatch):
    # Simulates a mistuned/over-aggressive threshold (the actual real-world
    # trigger for this guardrail) rather than a pathological cloud shape:
    # a single ordinary population, with the density-outlier threshold
    # cranked aggressive enough to flag a large chunk of normal variance.
    monkeypatch.setattr(cc, "_MAD_K", 0.05)
    rng = np.random.default_rng(7)
    xyz = _plane_cloud(rng, n=5000, span=5.0)
    result = cc.clean_cloud(cc.RawScanData(xyz=xyz))
    assert result.stats["pct_removed"] > cc._MAX_REMOVED_FRAC
    assert any("guardrail" in w for w in result.warnings)
    # Still returns a usable result -- never raises, never blocks a batch.
    assert result.keep_mask.shape == (len(xyz),)


# ── LAS/LAZ reader ──────────────────────────────────────────────────────────

def test_read_las_station_intensity_and_extra_dim_normals(tmp_path):
    import laspy

    n = 500
    rng = np.random.default_rng(8)
    header = laspy.LasHeader(point_format=6, version="1.4")
    header.add_extra_dim(laspy.ExtraBytesParams(name="NormalX", type=np.float32))
    header.add_extra_dim(laspy.ExtraBytesParams(name="NormalY", type=np.float32))
    header.add_extra_dim(laspy.ExtraBytesParams(name="NormalZ", type=np.float32))
    las = laspy.LasData(header)
    xyz = rng.uniform(0, 10, (n, 3))
    las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    las.intensity = rng.uniform(50, 150, n).astype(np.uint16)
    normals = rng.normal(0, 1, (n, 3))
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    las.NormalX = normals[:, 0].astype(np.float32)
    las.NormalY = normals[:, 1].astype(np.float32)
    las.NormalZ = normals[:, 2].astype(np.float32)
    path = tmp_path / "test.laz"
    las.write(str(path))

    data = cc.read_las_station(path)
    assert data.xyz.shape == (n, 3)
    assert data.intensity is not None
    assert data.normals is not None
    assert np.allclose(data.normals[:10], normals[:10].astype(np.float32), atol=1e-5)
    assert data.row is None and data.col is None   # unstructured, no raster ever


def test_read_las_station_no_extras_degrades_gracefully(tmp_path):
    import laspy

    n = 200
    rng = np.random.default_rng(9)
    header = laspy.LasHeader(point_format=0, version="1.2")   # no RGB, no color at all
    las = laspy.LasData(header)
    xyz = rng.uniform(0, 10, (n, 3))
    las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    path = tmp_path / "bare.laz"
    las.write(str(path))

    data = cc.read_las_station(path)
    assert data.xyz.shape == (n, 3)
    assert data.rgb is None
    assert data.normals is None
    # `intensity` is a standard LAS field present in every point format, so
    # the reader returns the (here, all-zero -- never set) array as-is;
    # "is this real signal" is intensity_anomaly_mask's job, not the
    # reader's -- confirmed it degrades to a no-op signal (not a crash) on
    # exactly this array via test_intensity_signal_disabled_when_all_zero.
    assert data.intensity is not None
    assert float(data.intensity.max()) == 0.0


# ── E57 reader: field discovery + read + mask + rotate ─────────────────────

def _write_spike_e57(path, xyz, normals, rotation_quat, translation):
    """Minimal raw-libe57 E57 writer carrying a custom 'nor:normalX/Y/Z'
    field plus a known pose -- pye57's own write_scan_raw() cannot emit an
    unlisted/patched field (confirmed: it only builds prototype nodes for a
    hardcoded set of standard fields), so this constructs the point
    prototype directly via libe57 primitives, mirroring what write_scan_raw
    does for the standard fields it DOES support."""
    import pye57
    from pye57 import libe57

    e57 = pye57.E57(str(path), mode="w")
    imf = e57.image_file
    imf.extensionsAdd("nor", "http://www.libe57.org/E57_NOR_surface_normals.txt")

    n = len(xyz)
    scan_node = libe57.StructureNode(imf)
    scan_node.set("guid", libe57.StringNode(imf, "{test}"))
    scan_node.set("name", libe57.StringNode(imf, "TestScan"))

    qw, qx, qy, qz = rotation_quat
    pose_node = libe57.StructureNode(imf)
    rot_node = libe57.StructureNode(imf)
    rot_node.set("w", libe57.FloatNode(imf, qw))
    rot_node.set("x", libe57.FloatNode(imf, qx))
    rot_node.set("y", libe57.FloatNode(imf, qy))
    rot_node.set("z", libe57.FloatNode(imf, qz))
    pose_node.set("rotation", rot_node)
    trans_node = libe57.StructureNode(imf)
    trans_node.set("x", libe57.FloatNode(imf, translation[0]))
    trans_node.set("y", libe57.FloatNode(imf, translation[1]))
    trans_node.set("z", libe57.FloatNode(imf, translation[2]))
    pose_node.set("translation", trans_node)
    scan_node.set("pose", pose_node)

    bbox_node = libe57.StructureNode(imf)
    bbox_node.set("xMinimum", libe57.FloatNode(imf, float(xyz[:, 0].min())))
    bbox_node.set("xMaximum", libe57.FloatNode(imf, float(xyz[:, 0].max())))
    bbox_node.set("yMinimum", libe57.FloatNode(imf, float(xyz[:, 1].min())))
    bbox_node.set("yMaximum", libe57.FloatNode(imf, float(xyz[:, 1].max())))
    bbox_node.set("zMinimum", libe57.FloatNode(imf, float(xyz[:, 2].min())))
    bbox_node.set("zMaximum", libe57.FloatNode(imf, float(xyz[:, 2].max())))
    scan_node.set("cartesianBounds", bbox_node)

    ibox = libe57.StructureNode(imf)
    ibox.set("rowMinimum", libe57.IntegerNode(imf, 0))
    ibox.set("rowMaximum", libe57.IntegerNode(imf, n - 1))
    ibox.set("columnMinimum", libe57.IntegerNode(imf, 0))
    ibox.set("columnMaximum", libe57.IntegerNode(imf, 0))
    ibox.set("returnMinimum", libe57.IntegerNode(imf, 0))
    ibox.set("returnMaximum", libe57.IntegerNode(imf, 0))
    scan_node.set("indexBounds", ibox)

    for key in ("acquisitionStart", "acquisitionEnd"):
        acq = libe57.StructureNode(imf)
        acq.set("dateTimeValue", libe57.FloatNode(imf, 0.0))
        acq.set("isAtomicClockReferenced", libe57.IntegerNode(imf, 0))
        scan_node.set(key, acq)

    points_prototype = libe57.StructureNode(imf)
    precision = libe57.E57_SINGLE
    cmin, cmax = xyz.min(axis=0), xyz.max(axis=0)
    center = (cmin + cmax) / 2
    points_prototype.set("cartesianX", libe57.FloatNode(imf, center[0], precision, cmin[0], cmax[0]))
    points_prototype.set("cartesianY", libe57.FloatNode(imf, center[1], precision, cmin[1], cmax[1]))
    points_prototype.set("cartesianZ", libe57.FloatNode(imf, center[2], precision, cmin[2], cmax[2]))
    points_prototype.set("nor:normalX", libe57.FloatNode(imf, 0.0, precision, -1.0, 1.0))
    points_prototype.set("nor:normalY", libe57.FloatNode(imf, 0.0, precision, -1.0, 1.0))
    points_prototype.set("nor:normalZ", libe57.FloatNode(imf, 0.0, precision, -1.0, 1.0))
    field_names = ["cartesianX", "cartesianY", "cartesianZ",
                   "nor:normalX", "nor:normalY", "nor:normalZ"]

    pye57.e57.SUPPORTED_POINT_FIELDS.setdefault("nor:normalX", "f")
    pye57.e57.SUPPORTED_POINT_FIELDS.setdefault("nor:normalY", "f")
    pye57.e57.SUPPORTED_POINT_FIELDS.setdefault("nor:normalZ", "f")

    arrays, buffers = e57.make_buffers(field_names, n)
    arrays["cartesianX"][:] = xyz[:, 0]
    arrays["cartesianY"][:] = xyz[:, 1]
    arrays["cartesianZ"][:] = xyz[:, 2]
    arrays["nor:normalX"][:] = normals[:, 0]
    arrays["nor:normalY"][:] = normals[:, 1]
    arrays["nor:normalZ"][:] = normals[:, 2]

    codecs = libe57.VectorNode(imf, True)
    points = libe57.CompressedVectorNode(imf, points_prototype, codecs)
    scan_node.set("points", points)
    e57.data3d.append(scan_node)
    writer = points.writer(buffers)
    writer.write(n)
    writer.close()
    e57.close()


def test_read_e57_station_discovers_and_correctly_transforms_normals(tmp_path):
    """End-to-end validation of the discovery -> read -> mask -> rotate
    mechanism (field name is a real E57 extension-namespace convention,
    'nor:normalX/Y/Z' -- NOT confirmed to be what Leica Register 360
    actually uses, since no real sample file is available yet; this test
    validates the MECHANISM, which is what the self-diagnosing fallback in
    read_e57_station exists to close the remaining gap for)."""
    pytest.importorskip("pye57")
    path = tmp_path / "spike.e57"
    rng = np.random.default_rng(10)
    n = 200
    xyz = rng.uniform(0, 5, (n, 3)).astype(np.float64)
    normals = rng.normal(0, 1, (n, 3))
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    normals = normals.astype(np.float32)

    theta = np.pi / 2   # 90 deg about Z
    quat = (np.cos(theta / 2), 0.0, 0.0, np.sin(theta / 2))
    translation = (10.0, 20.0, 0.0)
    _write_spike_e57(path, xyz, normals, quat, translation)

    warnings = []
    results = cc.read_e57_station(path, warnings)
    assert len(results) == 1
    r = results[0]
    assert warnings == []
    assert r.normals is not None

    R = np.array([[np.cos(theta), -np.sin(theta), 0],
                  [np.sin(theta), np.cos(theta), 0],
                  [0, 0, 1]])
    expected_xyz = (R @ xyz.T).T + np.array(translation)
    assert np.allclose(r.xyz, expected_xyz, atol=1e-4)

    # Normals must be ROTATED ONLY -- never translated. This is the one
    # place a copy-paste of the position-transform logic would silently
    # corrupt every station's normal field.
    expected_normals = (R @ normals.T).T
    assert np.allclose(r.normals, expected_normals, atol=1e-4)
    wrongly_translated = expected_normals + np.array(translation)
    assert not np.allclose(r.normals, wrongly_translated, atol=1e-2)


def test_e57_candidate_normal_fields_no_match_returns_none():
    assert cc._e57_candidate_normal_fields(
        ["cartesianX", "cartesianY", "cartesianZ", "intensity"]
    ) is None


def test_e57_candidate_normal_fields_matches_known_convention():
    fields = ["cartesianX", "cartesianY", "cartesianZ",
              "nor:normalX", "nor:normalY", "nor:normalZ"]
    assert cc._e57_candidate_normal_fields(fields) == (
        "nor:normalX", "nor:normalY", "nor:normalZ"
    )


# ── Caching ─────────────────────────────────────────────────────────────────

def test_cache_round_trip(tmp_path):
    rng = np.random.default_rng(11)
    xyz = rng.uniform(0, 10, (1000, 3))
    rgb = rng.integers(0, 255, (1000, 3)).astype(np.uint8)
    source = tmp_path / "scan.laz"
    source.write_bytes(b"placeholder")   # only stat() is read, contents irrelevant here

    laz_path, json_path = cc.write_cache(source, tmp_path, xyz, rgb, {"n_total": 1000})
    assert laz_path.exists() and json_path.exists()

    meta = json.loads(json_path.read_text())
    assert meta["source_path"] == str(source)
    assert meta["algo_version"] == cc._CLEAN_ALGO_VERSION

    import laspy
    las = laspy.read(str(laz_path))
    assert len(las.x) == 1000
    assert np.allclose(np.column_stack([las.x, las.y, las.z]), xyz, atol=1e-3)


def test_is_cache_valid_detects_source_change(tmp_path):
    from types import SimpleNamespace

    source = tmp_path / "scan.laz"
    source.write_bytes(b"v1")
    xyz = np.random.default_rng(0).uniform(0, 10, (100, 3))
    cc.write_cache(source, tmp_path, xyz, None, {"n_total": 100})

    cd = SimpleNamespace(path=source)
    proj = SimpleNamespace(output_dir=tmp_path)
    assert cc.is_cache_valid(cd, proj)

    source.write_bytes(b"v2 -- different size, different mtime")
    assert not cc.is_cache_valid(cd, proj)


def test_is_cache_valid_false_when_missing(tmp_path):
    from types import SimpleNamespace
    cd = SimpleNamespace(path=tmp_path / "nope.laz")
    proj = SimpleNamespace(output_dir=tmp_path)
    (tmp_path / "nope.laz").write_bytes(b"x")
    assert not cc.is_cache_valid(cd, proj)


def test_resolve_effective_clouds_swaps_only_valid_cached(tmp_path):
    from dataclasses import dataclass as dc
    from types import SimpleNamespace

    @dc
    class FakeCloudDef:
        name: str
        path: object
        group: object = None
        clean: object = None

    src_clean = tmp_path / "a.laz"
    src_clean.write_bytes(b"a")
    src_uncached = tmp_path / "b.laz"
    src_uncached.write_bytes(b"b")
    src_off = tmp_path / "c.laz"
    src_off.write_bytes(b"c")

    xyz = np.random.default_rng(0).uniform(0, 10, (50, 3))
    cc.write_cache(src_clean, tmp_path, xyz, None, {"n_total": 50})

    clouds = [
        FakeCloudDef(name="a", path=src_clean, group="g", clean=None),
        FakeCloudDef(name="b", path=src_uncached, group="g", clean=None),
        FakeCloudDef(name="c", path=src_off, group="g", clean=False),
    ]
    proj = SimpleNamespace(
        clouds=clouds, output_dir=tmp_path,
        effective_clean=lambda cd: cd.clean if cd.clean is not None else True,
    )

    out, warnings = cc.resolve_effective_clouds(proj)
    by_name = {cd.name: cd for cd in out}
    assert by_name["a"].path != src_clean   # swapped to the cache file
    assert by_name["b"].path == src_uncached  # cleaning wanted, no cache -> unchanged + warned
    assert by_name["c"].path == src_off       # cleaning off -> always unchanged
    assert len(warnings) == 1
    assert warnings[0].startswith("b:")
