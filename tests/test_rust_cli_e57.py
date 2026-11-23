"""Stage 2 oracle test: the Rust CLI's E57 reader (`c2s dump-cloud`) against
`cli._load_e57` (pye57 / libE57). Synthetic files are written by the Rust
`e57` crate (`c2s _write-e57`), so they can use prototypes pye57's writer
can't (scaled-integer / float colours, float invalid states); pye57 reads
them as the oracle. Skipped when rust-cli isn't built.

Bar (user decision 2026-11-20): identical renders. Files without a pose
(no BLAS involved) must be bit-identical on any machine. A posed scan goes
through numpy's BLAS, whose rounding order depends on the CPU's OpenBLAS
kernel (the Rust side reproduces the order measured on the dev laptop), and
spherical scans through sin/cos -- those are held to <= 1 ulp, and the real
files additionally to identical X-ray + surface renders, so the Flatpak
build gate can't fail on a machine whose BLAS rounds differently."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

from cloud2section import cli, geometry, projection

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")

XYZ_D = [{"name": f"cartesian{a}", "type": "double"} for a in "XYZ"]
XYZ_S = [{"name": f"cartesian{a}", "type": "scaled", "min": -2**31, "max": 2**31,
          "scale": 0.0001, "offset": o} for a, o in zip("XYZ", (2600000.0, 1200000.0, 400.0))]
INV_I = [{"name": "cartesianInvalidState", "type": "integer", "min": 0, "max": 2}]
COL_I = [{"name": f"color{c}", "type": "integer", "min": 0, "max": 255} for c in ("Red", "Green", "Blue")]
COL_F = [{"name": f"color{c}", "type": "single", "min": 0.0, "max": 1.0} for c in ("Red", "Green", "Blue")]
COL_SC = [{"name": f"color{c}", "type": "scaled", "min": 0, "max": 510, "scale": 0.5, "offset": 0.0}
          for c in ("Red", "Green", "Blue")]
SPH = [{"name": n, "type": "double"} for n in ("sphericalRange", "sphericalAzimuth", "sphericalElevation")]
POSE = {"q": [0.8, 0.0004, 0.0004, -0.6], "t": [121.103, -23.848, 5.684]}   # not unit -> normalised


def _pts(rng, n, xyz, extra):
    if xyz == "d":
        cols = [rng.uniform(-40, 40, n), rng.uniform(-40, 40, n), rng.uniform(-3, 12, n)]
    elif xyz == "s":
        cols = [rng.integers(-500000, 500000, n) for _ in range(3)]
    else:   # spherical
        cols = [rng.uniform(0.5, 60, n), rng.uniform(-np.pi, np.pi, n), rng.uniform(-1.5, 1.5, n)]
    for e in extra:
        cols.append(e(rng, n))
    return [[v.item() for v in row] for row in zip(*cols)]


def _scan(rng, n, xyz="d", inv=None, col=None, colgen=None, pose=None):
    proto = {"d": XYZ_D, "s": XYZ_S, "p": SPH}[xyz] + (inv or []) + (col or [])
    extra = []
    if inv is INV_I:
        extra.append(lambda r, n: r.choice([0, 0, 0, 1, 2], n))
    if col:
        extra += [colgen] * 3
    return {"prototype": proto, "pose": pose, "points": _pts(rng, n, xyz, extra)}


i255 = lambda r, n: r.integers(0, 256, n)
CASES = {
    "plain": lambda r: [_scan(r, 3001)],
    "scaled_pose_invalid_colour": lambda r: [_scan(r, 3001, "s", INV_I, COL_I, i255, POSE)],
    "float_colour_0_1": lambda r: [_scan(r, 3001, col=COL_F, colgen=lambda r, n: r.choice([0.0, 0.3, 0.999, 1.0], n))],
    "scaled_colour": lambda r: [_scan(r, 3001, col=COL_SC, colgen=lambda r, n: r.integers(0, 511, n))],
    # 3001 points / 1000-point chunks: the last chunk has ONE point, which
    # numpy sends through dgemv instead of dgemm (different FMA order)
    # (float invalid states -- some PDAL files -- can't be written by the e57
    # crate, so that truncation path is untested)
    "colour_then_none": lambda r: [_scan(r, 2000, col=COL_I, colgen=i255), _scan(r, 2000, pose=POSE)],
    "none_then_colour": lambda r: [_scan(r, 2000), _scan(r, 2000, col=COL_I, colgen=i255, pose=POSE)],
    "all_zero_colour": lambda r: [_scan(r, 3001, col=COL_I, colgen=lambda r, n: r.integers(0, 5, n))],
    # integer 0/1 colours per 1000-point chunk: chunk 1 dark (0/1 -> x255),
    # chunk 2 normal -- the per-chunk "max <= 1" rule
    "per_chunk_scale_rule": lambda r: [{"prototype": XYZ_D + COL_I, "pose": None, "points":
        _pts(r, 1000, "d", [lambda r, n: r.integers(0, 2, n)] * 3)
        + _pts(r, 1000, "d", [i255] * 3)}],
    "spherical": lambda r: [_scan(r, 3001, "p", pose=POSE)],
}
CHUNK = 1000


def _write(tmp_path, case):
    p = tmp_path / f"{case}.e57"
    spec = {"scans": CASES[case](np.random.default_rng(len(case)))}
    out = subprocess.run([str(BIN), "_write-e57", str(p)], input=json.dumps(spec),
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return p


def _load_both(p, monkeypatch, tmp_path, chunk=None):
    raw = tmp_path / "cloud.raw"          # never next to the scan (user data)
    env = dict(os.environ)
    if chunk:
        env["C2S_E57_CHUNK_PTS"] = str(chunk)
        d = cli._iter_e57_scan_chunks.__defaults__
        monkeypatch.setattr(cli._iter_e57_scan_chunks, "__defaults__", (chunk,) + d[1:])
    out = subprocess.run([str(BIN), "dump-cloud", str(p), "--raw", str(raw)],
                         capture_output=True, text=True, env=env)
    xyz, rgb = cli._load_e57(p)
    assert out.returncode == 0, out.stderr
    b = raw.read_bytes()
    n = len(xyz)
    rs_xyz = np.frombuffer(b[:n * 24], "<f8").reshape(-1, 3)
    rs_rgb = np.frombuffer(b[n * 24:], np.uint8).reshape(-1, 3) if len(b) > n * 24 else None
    assert json.loads(out.stdout)["n"] == n
    return (xyz, rgb), (rs_xyz, rs_rgb)


POSED_OR_TRIG = {"scaled_pose_invalid_colour", "colour_then_none", "none_then_colour", "spherical"}


def _max_ulp(a, b):
    assert a.shape == b.shape
    return int(np.abs(a.view(np.int64) - b.view(np.int64)).max()) if a.size else 0


@pytest.mark.parametrize("case", sorted(CASES))
def test_synthetic(tmp_path, monkeypatch, case):
    p = _write(tmp_path, case)
    (xyz, rgb), (rx, rr) = _load_both(p, monkeypatch, tmp_path, chunk=CHUNK)
    if case in POSED_OR_TRIG:
        assert _max_ulp(rx, xyz) <= 1
    else:
        assert np.array_equal(rx, xyz)
    assert (rgb is None) == (rr is None)
    if rgb is not None:
        assert np.array_equal(rr, rgb)


def test_cases_exercise_what_they_claim(tmp_path, monkeypatch):
    """Guard the oracle: the edge cases must actually produce the edge."""
    (_, rgb), _ = _load_both(_write(tmp_path, "per_chunk_scale_rule"), monkeypatch, tmp_path, chunk=CHUNK)
    assert set(np.unique(rgb[:1000])) <= {0, 255} and rgb[1000:].max() > 1
    (_, rgb), _ = _load_both(_write(tmp_path, "colour_then_none"), monkeypatch, tmp_path, chunk=CHUNK)
    assert rgb is None
    (xyz, _), _ = _load_both(_write(tmp_path, "scaled_pose_invalid_colour"), monkeypatch, tmp_path, chunk=CHUNK)
    assert 1000 < len(xyz) < 3001   # invalid points were dropped


def test_unrepresentable_colour_fails_both(tmp_path):
    p = tmp_path / "bad.e57"
    col = [{"name": f"color{c}", "type": "integer", "min": 0, "max": 1000} for c in ("Red", "Green", "Blue")]
    spec = {"scans": [{"prototype": XYZ_D + col, "pose": None, "points": [[0.0, 0.0, 0.0, 700, 1, 1]]}]}
    subprocess.run([str(BIN), "_write-e57", str(p)], input=json.dumps(spec), check=True, text=True)
    with pytest.raises(Exception):
        cli._load_e57(p)
    assert subprocess.run([str(BIN), "dump-cloud", str(p)], capture_output=True).returncode != 0


def _renders(xyz, rgb):
    """X-ray plan + surface facade PNG bytes of a cloud (the user's bar)."""
    lo, hi = xyz.min(0), xyz.max(0)
    mid = (lo + hi) / 2
    out = []
    img, *_ = projection.generate_xray(xyz, np.zeros(3), np.array([1.0, 0, 0]), np.array([0, 1.0, 0]),
                                       np.array([0, 0, 1.0]), 0.02, lo[2], hi[2])
    out.append(img.tobytes())
    origin, u, v, n, _len = geometry.define_vertical_plane([lo[0], mid[1]], [hi[0], mid[1]])
    img, *_ = projection.generate_surface(xyz, rgb, origin, u, v, n, 0.02,
                                          -10000.0, 100.0, point_size=2)
    out.append(img.tobytes())
    return out


@pytest.mark.parametrize("name", ["Scan data to keep.e57", "Residual reflection and through glass.e57"])
def test_real_e57(tmp_path, monkeypatch, name):
    p = ROOT / "TestProject" / name
    if not p.exists():
        pytest.skip("TestProject not present")
    (xyz, rgb), (rx, rr) = _load_both(p, monkeypatch, tmp_path)   # production chunk size
    assert _max_ulp(rx, xyz) <= 1
    print(f"{name}: {int((rx != xyz).any(1).sum())} of {len(xyz)} points differ in the last bit")
    assert (rgb is None) == (rr is None)
    if rgb is not None:
        assert np.array_equal(rr, rgb)
    assert _renders(rx, rr) == _renders(xyz, rgb)
