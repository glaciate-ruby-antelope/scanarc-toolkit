"""Stage 2 oracle test: the Rust CLI's LAS/LAZ reader (`c2s dump-cloud`)
must return bit-identical float64 XYZ and uint8 RGB to `cli._load_las`.
Uses small synthetic files (every colour edge case) plus the real
TestProject roof LAZ when present. Skipped when rust-cli isn't built."""

import hashlib
import json
import subprocess
from pathlib import Path

import laspy
import numpy as np
import pytest

from cloud2section import cli

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


def _py(path):
    xyz, rgb = cli._load_las(path)
    return {"n": len(xyz),
            "xyz": hashlib.sha256(np.ascontiguousarray(xyz, "<f8").tobytes()).hexdigest(),
            "rgb": None if rgb is None else hashlib.sha256(np.ascontiguousarray(rgb).tobytes()).hexdigest()}


def _rs(path):
    out = subprocess.run([str(BIN), "dump-cloud", str(path)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _write(path, fmt, n, seed, colour=None, scale=0.001, offset=(2600000.0, 1200000.0, 400.0)):
    rng = np.random.default_rng(seed)
    hdr = laspy.LasHeader(point_format=fmt, version="1.4")
    hdr.scales = np.array([scale] * 3)
    hdr.offsets = np.array(offset)
    las = laspy.LasData(hdr)
    las.x = offset[0] + rng.uniform(-50, 50, n)
    las.y = offset[1] + rng.uniform(-50, 50, n)
    las.z = offset[2] + rng.uniform(0, 20, n)
    if colour is not None:
        for ch in ("red", "green", "blue"):
            setattr(las, ch, colour(rng, n))
    las.write(str(path))
    return path


CASES = {
    "no_colour_las": (".las", 6, None),
    "full_16bit_colour_laz": (".laz", 7, lambda r, n: r.integers(0, 65536, n, dtype=np.uint16)),
    "8bit_values_in_16bit": (".laz", 2, lambda r, n: r.integers(0, 256, n, dtype=np.uint16)),   # all < 256 -> rgb 0 -> dropped
    "just_above_threshold": (".las", 3, lambda r, n: np.full(n, 5 * 256, dtype=np.uint16)),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_synthetic(tmp_path, case):
    ext, fmt, colour = CASES[case]
    p = _write(tmp_path / f"c{ext}", fmt, 200_003, seed=len(case), colour=colour)
    assert _rs(p) == _py(p)


def test_real_roof_laz():
    p = ROOT / "TestProject" / "Roof - Photogrammetry.laz"
    if not p.exists():
        pytest.skip("TestProject not present")
    assert _rs(p) == _py(p)
