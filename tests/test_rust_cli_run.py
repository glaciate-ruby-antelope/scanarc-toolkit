"""Stage 2 oracle test: `c2s run` against `cloud2section run` on a scratch
project over the real TestProject clouds (roof LAZ with colour + a posed
E57): surface facade with a per-cloud point size, X-ray section with the
cut overlay, plan with a rotated region, surface plan, print pages on
(numbered filenames), CAD tiles on. Python runs first, outputs are
snapshotted, the folder is reset, Rust runs in the same paths: identical
sections.json and macro bytes, identical PNG pixels, same files, same
warnings. Then a `--only` re-run over the existing outputs, both sides.
Skipped when rust-cli isn't built or TestProject is absent."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_rust_cli_commands import _same_pixels, _snapshot

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
TP = ROOT / "TestProject"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")

TOML = '''
[project]
name = "Run Test"
output_dir = "sections"
cell_size = 0.01
page_template = "<built-in>"
tile_big_png = true
transparent_background = true

[[clouds]]
name = "roof"
path = "{roof}"

[[clouds]]
name = "scan"
path = "{scan}"

[[facades]]
name = "Nord"
points = [[{x0}, {ym}], [{x1}, {ym2}]]
render_mode = "surface"
include_layout = true
cloud_point_sizes = {{ roof = 4 }}

[[sections]]
name = "A - A"
points = [[{xm}, {y0}], [{xm2}, {y1}]]
w_front = 3
include_layout = true
cut_point_size = 3

[[plans]]
name = "EG"
z_bottom = {z0}
z_top = {zm}
include_layout = true
clouds = ["roof"]

[[plans.regions]]
name = "wing"
points = [[{xm}, {ym}], [{x1}, {y1}]]
z_bottom = {zm}
z_top = {z1}
angle_deg = 20.0

[[plans]]
name = "Dach"
z_bottom = {zm}
z_top = {z1}
render_mode = "surface"
clouds = ["roof"]
'''


def _clouds():
    roof, scan = TP / "Roof - Photogrammetry.laz", TP / "Residual reflection and through glass.e57"
    if not roof.exists() or not scan.exists():
        pytest.skip("TestProject not present")
    return roof, scan


def _bounds(roof):
    import laspy
    with laspy.open(roof) as f:
        h = f.header
        return h.mins, h.maxs


def _write_project(d):
    roof, scan = _clouds()
    lo, hi = _bounds(roof)
    mid = (lo + hi) / 2
    d.mkdir()
    (d / "p.toml").write_text(TOML.format(
        roof=roof, scan=scan, x0=lo[0], x1=hi[0], xm=mid[0], xm2=mid[0] + 0.3,
        y0=lo[1], y1=hi[1], ym=mid[1], ym2=mid[1] + 0.2, z0=lo[2] - 1, zm=mid[2], z1=hi[2] + 1))


def _run(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def _warnings(err):
    return [l for l in err.splitlines() if "[WARNING]" in l]


def _compare_run(d, args):
    before = _snapshot(d)
    py = _run([sys.executable, "-m", "cloud2section", *args], d)
    assert py[0] == 0, py[2]
    py_files = _snapshot(d)
    shutil.rmtree(d)
    d.mkdir()
    for rel, data in before.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    rs = _run([str(BIN), *args], d)
    assert rs[0] == 0, rs[2]
    rs_files = _snapshot(d)
    assert _warnings(rs[2]) == _warnings(py[2])
    assert rs[1] == py[1]                     # the whole console output
    assert sorted(rs_files) == sorted(py_files)
    for rel in py_files:
        if rel.suffix == ".png" and rs_files[rel] != py_files[rel]:
            _same_pixels(py_files[rel], rs_files[rel], rel)
        elif rel.suffix != ".svg":
            assert rs_files[rel] == py_files[rel], rel
    return py, rs


def test_run_full_then_only(tmp_path):
    d = tmp_path / "proj"
    _write_project(d)
    py, rs = _compare_run(d, ["run", "p.toml"])
    # the per-element summary lines match too
    pick = lambda out: [l for l in out.splitlines() if " px  |  " in l]  # noqa: E731
    assert pick(rs[1]) == pick(py[1])
    _compare_run(d, ["run", "p.toml", "--only", "EG", "--no-macro"])
