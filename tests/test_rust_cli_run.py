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

import numpy as np
import pytest

from test_rust_cli_commands import _same_pixels, _snapshot

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
TP = ROOT / "TestProject"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


@pytest.fixture(autouse=True)
def _dev_blas_order():
    from _blas_guard import require_dev_blas_order
    require_dev_blas_order()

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
    for child in d.iterdir():            # reset the contents (d may be a symlink)
        shutil.rmtree(child) if child.is_dir() else child.unlink()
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


GEO = '''
[project]
name = "Geo"
output_dir = "out"
cell_size = 0.02
{extra}
[[clouds]]
name = "lv95"
path = "lv95.laz"
{more_clouds}
[[facades]]
name = "Nord"
points = [[-40.0, 0.0], [40.0, 5.0]]

[[sections]]
name = "A - A"
points = [[0.0, -40.0], [3.0, 40.0]]

[[plans]]
name = "EG"
z_bottom = -5.0
z_top = 25.0
'''


def _lv95_project(d, extra, more_clouds=""):
    from test_rust_cli_clouds import _write
    d.mkdir()
    _write(d / "lv95.laz", 7, 60_000, seed=5,
           colour=lambda r, n: r.integers(0, 65536, n, dtype=np.uint16))
    (d / "p.toml").write_text(GEO.format(extra=extra, more_clouds=more_clouds))


@pytest.mark.parametrize("extra", [
    "origin_e = 2600000.0\norigin_n = 1200000.0\norigin_elevation = 400.0",
    "origin_e = 2600010.5\norigin_n = 1199990.25\norigin_elevation = 405.0\nnorth_deg = 12.5",
])
def test_run_georeferenced_and_rotated(tmp_path, extra):
    d = tmp_path / "proj"
    _lv95_project(d, extra)
    _compare_run(d, ["run", "p.toml"])


def test_run_rotated_local_cloud(tmp_path):
    """north_deg alone (the GUI's Align tool on a local cloud): rotation, no
    translation."""
    d = tmp_path / "proj"
    _write_project(d)
    t = d / "p.toml"
    t.write_text(t.read_text().replace('page_template = "<built-in>"', 'north_deg = 12.5'))
    _compare_run(d, ["run", "p.toml", "--no-macro"])


@pytest.mark.parametrize("case", ["missing_origin", "mixed_frames"])
def test_run_refusals(tmp_path, case):
    d = tmp_path / "proj"
    roof, _scan = _clouds()
    more = f'[[clouds]]\nname = "local"\npath = "{roof}"\n' if case == "mixed_frames" else ""
    _lv95_project(d, "origin_e = 2600000.0\norigin_n = 1200000.0" if case == "mixed_frames" else "", more)
    py = _run([sys.executable, "-m", "cloud2section", "run", "p.toml"], d)
    rs = _run([str(BIN), "run", "p.toml"], d)
    assert py[0] != 0 and rs[0] == py[0]
    assert rs[2].strip().splitlines()[-1] == py[2].strip().splitlines()[-1]


def test_run_from_symlinked_folder(tmp_path):
    """sections.json/macro carry resolved paths (Path.resolve follows
    symlinks) -- same on both sides when the project is opened through a
    symlink (a synced folder, a linked drive)."""
    real = tmp_path / "real"
    _write_project(real)
    t = real / "p.toml"
    t.write_text(t.read_text().replace("tile_big_png = true", "tile_big_png = false"))
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    _compare_run(link, ["run", "p.toml", "--only", "A - A"])


STREAM_TOML = '''
[project]
name = "Stream"
output_dir = "sections"
cell_size = 0.01
transparent_background = {tr}

[[clouds]]
name = "keep"
path = "{keep}"

[[clouds]]
name = "glass"
path = "{glass}"

[[facades]]
name = "Nord"
points = [[{x0}, {ym}], [{x1}, {ym2}]]
render_mode = "surface"
cloud_point_sizes = {{ glass = 5 }}

[[sections]]
name = "A - A"
points = [[{xm}, {y0}], [{xm2}, {y1}]]
cut_point_size = 4

[[plans]]
name = "EG"
z_bottom = {z0}
z_top = {zm}

[[plans.regions]]
name = "r"
points = [[{xm}, {ym}], [{x1}, {y1}]]
z_bottom = {zm}
z_top = {z1}
angle_deg = 15.0

[[plans]]
name = "Dach"
z_bottom = {zm}
z_top = {z1}
render_mode = "surface"
clouds = ["keep"]
'''

PY_STREAM = """
import sys
import cloud2section.cli as c
n = int(sys.argv[1])
c._available_ram_gb = lambda: 0.001
c._STREAM_E57_CHUNK_PTS = n
d = c.CloudUnitReader.__init__.__defaults__
c.CloudUnitReader.__init__.__defaults__ = (n,) + d[1:]
sys.argv = ["cloud2section"] + sys.argv[2:]
c.main()
"""


@pytest.mark.parametrize("chunk,tr", [(20_000_000, "false"), (300_000, "true")])
def test_run_streaming(tmp_path, chunk, tr):
    import os
    keep, glass = TP / "Scan data to keep.e57", TP / "Residual reflection and through glass.e57"
    if not keep.exists():
        pytest.skip("TestProject not present")
    xyz, _ = __import__("cloud2section.cli", fromlist=["x"])._load_e57(keep)
    lo, hi = xyz.min(0), xyz.max(0)
    mid = (lo + hi) / 2
    d = tmp_path / "proj"
    d.mkdir()
    (d / "p.toml").write_text(STREAM_TOML.format(
        tr=tr, keep=keep, glass=glass, x0=lo[0], x1=hi[0], xm=mid[0], xm2=mid[0] + 0.3,
        y0=lo[1], y1=hi[1], ym=mid[1], ym2=mid[1] + 0.2, z0=lo[2] - 1, zm=mid[2], z1=hi[2] + 1))
    script = tmp_path / "py_stream.py"
    script.write_text(PY_STREAM)
    before = _snapshot(d)
    py = _run([sys.executable, str(script), str(chunk), "run", "p.toml", "--jobs", "0"], d)
    assert py[0] == 0, py[2]
    assert "streaming 100%" in py[1]
    py_files = _snapshot(d)
    for child in d.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for rel, data in before.items():
        (d / rel).write_bytes(data)
    env = dict(os.environ, C2S_AVAILABLE_RAM_GB="0.001", C2S_STREAM_CHUNK_PTS=str(chunk))
    r = subprocess.run([str(BIN), "run", "p.toml", "--jobs", "0"], cwd=d, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    # Rust renders all streaming elements over the same clouds together
    # (one shared read per pass), so its "▸ rendering" / progress lines come
    # in a different order; everything else matches line for line.
    import re
    drop = lambda out: [l for l in out.splitlines()  # noqa: E731
                        if "▸ rendering" not in l and not re.search(r": streaming \d+%", l)]
    assert drop(r.stdout) == drop(py[1])
    names = re.findall(r"▸ rendering (.+?) …", py[1])
    assert sorted(re.findall(r"▸ rendering (.+?) …", r.stdout)) == sorted(names)
    assert ": streaming 100%" in r.stdout
    assert _warnings(r.stderr) == _warnings(py[2])
    rs_files = _snapshot(d)
    assert sorted(rs_files) == sorted(py_files)
    for rel in py_files:
        if rel.suffix == ".png" and rs_files[rel] != py_files[rel]:
            _same_pixels(py_files[rel], rs_files[rel], rel)
        else:
            assert rs_files[rel] == py_files[rel], rel
