"""Stage 2 oracle test: the Rust render pipeline (`rust-cli/src/render.rs`,
test hook `c2s _render-xray`) against `projection.generate_xray` on the
real TestProject clouds -- same image bounds (float-exact), same cell size,
same pixels. The projection reproduces numpy's BLAS rounding order as
measured on the dev laptop; another CPU may round an ulp differently, which
the agreed bar (identical renders) tolerates in principle, so a mismatch
here on another machine is worth a look, not an automatic bug. Skipped when
rust-cli isn't built or TestProject is absent."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cloud2section import cli, geometry, projection

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")
CLOUDS = ["Roof - Photogrammetry.laz", "Scan data to keep.e57"]


@pytest.fixture(scope="module", params=CLOUDS)
def cloud(request):
    p = ROOT / "TestProject" / request.param
    if not p.exists():
        pytest.skip("TestProject not present")
    xyz, _ = cli._load_las(p) if p.suffix == ".laz" else cli._load_e57(p)
    return p, xyz


def _cases(xyz):
    lo, hi = xyz.min(0), xyz.max(0)
    mid = (lo + hi) / 2
    o, u, v, n, _ = geometry.define_vertical_plane([lo[0], mid[1]], [hi[0], mid[1] + 0.3])
    X, Y, Z = np.eye(3)
    return {
        "facade": (o, u, v, n, 0.005, -10000.0, 0.0, None, False, False),
        "section_transparent_dark": (o, u, v, n, 0.01, -2.0, 0.5, None, True, True),
        "plan": (np.zeros(3), X, Y, Z, 0.005, float(lo[2]), float(mid[2]), None, True, False),
        "v_clip": (o, u, v, n, 0.02, -10000.0, 100.0, (float(lo[2]) + 1, float(hi[2]) - 1), False, True),
        "flat_slab": (np.zeros(3), X, Y, Z, 0.01, float(mid[2]), float(mid[2]), None, False, False),
    }


@pytest.mark.parametrize("case", ["facade", "section_transparent_dark", "plan", "v_clip", "flat_slab"])
def test_generate_xray(tmp_path, cloud, case):
    path, xyz = cloud
    o, u, v, n, cell, wmin, wmax, vclip, tr, dk = _cases(xyz)[case]
    try:
        img, *bounds = projection.generate_xray(xyz, o, u, v, n, cell, wmin, wmax, 64, 0.0, 0.001,
                                                vclip, tr, dk)
    except ValueError as e:
        img, bounds = None, str(e)
    spec = dict(cloud=str(path), origin=[float(x) for x in o], u=[float(x) for x in u],
                v=[float(x) for x in v], n=[float(x) for x in n], cell=cell, w_min=wmin, w_max=wmax,
                layers=64, padding=0.0, clip=0.001, v_clip=vclip, transparent=tr, dark=dk,
                out=str(tmp_path / "x.png"))
    r = subprocess.run([str(BIN), "_render-xray"], input=json.dumps(spec), capture_output=True, text=True)
    if img is None:
        assert r.returncode != 0 and r.stderr.strip() == bounds
        return
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got[:5] == [float(b) for b in bounds]
    assert got[5:] == [img.size[0], img.size[1]]
    with Image.open(tmp_path / "x.png") as g:
        assert g.mode == img.mode
        assert np.array_equal(np.asarray(g), np.asarray(img))


@pytest.mark.parametrize("n", [1, 2, 7, 101, 1000])
def test_percentile_and_connected_range_small(tmp_path, n):
    """Small/degenerate inputs: the clip branch only runs above 100 points,
    single-point and flat extents."""
    rng = np.random.default_rng(n)
    pts = np.c_[rng.normal(0, 3, n), rng.normal(0, 1, n), rng.uniform(0, 4, n)]
    if n > 5:
        pts[:3] += 40.0          # outliers past an air gap
    p = tmp_path / "c.laz"
    import laspy
    hdr = laspy.LasHeader(point_format=3, version="1.2")
    hdr.scales = np.array([0.001] * 3)
    hdr.offsets = np.zeros(3)
    las = laspy.LasData(hdr)
    las.x, las.y, las.z = pts.T
    las.write(str(p))
    xyz, _ = cli._load_las(p)
    X, Y, Z = np.eye(3)
    img, *bounds = projection.generate_xray(xyz, np.zeros(3), X, Y, Z, 0.01, -100.0, 100.0)
    spec = dict(cloud=str(p), origin=[0.0] * 3, u=list(X), v=list(Y), n=list(Z), cell=0.01,
                w_min=-100.0, w_max=100.0, layers=64, padding=0.0, clip=0.001, v_clip=None,
                transparent=False, dark=False, out=str(tmp_path / "x.png"))
    r = subprocess.run([str(BIN), "_render-xray"], input=json.dumps(spec), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)[:5] == [float(b) for b in bounds]
    with Image.open(tmp_path / "x.png") as g:
        assert np.array_equal(np.asarray(g), np.asarray(img))
