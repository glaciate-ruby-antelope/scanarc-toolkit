"""`_load_all_clouds` streams E57 clouds straight into the shared
concatenation buffer (`_fill_e57_into`) instead of loading each cloud into
its own arrays and copying them in -- the old path held every cloud twice
at load time (a real 246M-point, 3-cloud project peaked at 16 GB for a
plain xray section, most of it just this). These tests pin the new path
bit-identical to the old "load each with _load_points, then concatenate"
result, across every colour rule (coloured, colourless, all-zero colour)
and mixed with a LAS cloud, with a non-identity georeference transform."""
from __future__ import annotations

import numpy as np
import pytest

from cloud2section import cli
from cloud2section.project import CloudDef, Transform


def _write_e57(path, n, colour: str, seed: int, pose: bool):
    import pye57
    rng = np.random.default_rng(seed)
    data = {
        "cartesianX": rng.uniform(-5, 5, n),
        "cartesianY": rng.uniform(-5, 5, n),
        "cartesianZ": rng.uniform(0, 3, n),
    }
    inv = np.zeros(n, dtype=np.int8)
    inv[::7] = 1
    data["cartesianInvalidState"] = inv
    if colour == "rgb":
        data["colorRed"] = rng.integers(0, 256, n).astype(np.uint8)
        data["colorGreen"] = rng.integers(0, 256, n).astype(np.uint8)
        data["colorBlue"] = rng.integers(0, 256, n).astype(np.uint8)
    elif colour == "zero":
        for k in ("colorRed", "colorGreen", "colorBlue"):
            data[k] = np.zeros(n, dtype=np.uint8)
    e57 = pye57.E57(str(path), mode="w")
    kw = {}
    if pose:
        kw = dict(rotation=np.array([np.cos(0.3), 0, 0, np.sin(0.3)]),
                  translation=np.array([1.5, -2.0, 0.25]))
    e57.write_scan_raw(data, **kw)
    e57.close()


def _write_las(path, n, seed: int, rgb: bool):
    import laspy
    rng = np.random.default_rng(seed)
    las = laspy.create(point_format=2 if rgb else 0, file_version="1.2")
    las.header.scales = [0.001] * 3
    las.x = rng.uniform(-5, 5, n)
    las.y = rng.uniform(-5, 5, n)
    las.z = rng.uniform(0, 3, n)
    if rgb:
        las.red = rng.integers(0, 65536, n)
        las.green = rng.integers(0, 65536, n)
        las.blue = rng.integers(0, 65536, n)
    las.write(str(path))


def _old_load_all(clouds, transform):
    """The pre-fix algorithm, verbatim in behaviour: load each cloud whole,
    concatenate; a colourless cloud becomes grey 128 once any cloud has RGB."""
    parts = [cli._load_points(cd.path, transform=transform) for cd in clouds]
    pts = np.concatenate([p for p, _ in parts])
    src = np.concatenate([np.full(len(p), i, np.uint16) for i, (p, _) in enumerate(parts)])
    if all(c is None for _, c in parts):
        return pts, None, src
    cols = np.concatenate([c if c is not None else np.full((len(p), 3), 128, np.uint8)
                           for p, c in parts])
    return pts, cols, src


@pytest.mark.parametrize("kinds", [
    ("rgb", "none", "zero"),
    ("none", "rgb"),          # colourless first: backfill-to-128 path
    ("none", "zero"),         # no usable colour anywhere -> None
    ("rgb", "las_rgb", "none"),
    ("las_none", "rgb"),
])
@pytest.mark.parametrize("transform", [
    None, Transform(translate=(-1.0, 2.0, -0.5), rotate_ccw_deg=12.5),
])
def test_matches_old_concatenation(tmp_path, kinds, transform):
    clouds = []
    for i, k in enumerate(kinds):
        if k.startswith("las_"):
            p = tmp_path / f"c{i}.las"
            _write_las(p, 300 + 40 * i, seed=i, rgb=(k == "las_rgb"))
        else:
            p = tmp_path / f"c{i}.e57"
            _write_e57(p, 500 + 50 * i, colour=k, seed=i, pose=(i % 2 == 0))
        clouds.append(CloudDef(name=f"c{i}", path=p))

    pts, cols, src, name_to_idx = cli._load_all_clouds(clouds, transform=transform)
    exp_pts, exp_cols, exp_src = _old_load_all(clouds, transform)

    assert name_to_idx == {f"c{i}": i for i in range(len(kinds))}
    np.testing.assert_array_equal(pts, exp_pts)
    np.testing.assert_array_equal(src, exp_src)
    if exp_cols is None:
        assert cols is None
    else:
        np.testing.assert_array_equal(cols, exp_cols)


def test_header_undercount_falls_back(tmp_path, monkeypatch):
    """A file holding more points than its header claims must not write
    past the buffer -- it falls back to the load-then-concatenate path."""
    a, b = tmp_path / "a.e57", tmp_path / "b.e57"
    _write_e57(a, 400, "rgb", 1, True)
    _write_e57(b, 300, "none", 2, False)
    clouds = [CloudDef("a", a), CloudDef("b", b)]
    real = cli._cloud_point_count
    monkeypatch.setattr(cli, "_cloud_point_count", lambda p: real(p) // 2)
    pts, cols, src, _ = cli._load_all_clouds(clouds)
    exp_pts, exp_cols, exp_src = _old_load_all(clouds, None)
    np.testing.assert_array_equal(pts, exp_pts)
    np.testing.assert_array_equal(cols, exp_cols)
    np.testing.assert_array_equal(src, exp_src)
