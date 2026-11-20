"""Stage 2 oracle test: the Rust CLI's project loader (`rust-cli/`,
`c2s dump-project`) must load every project exactly like
`cloud2section.project.load_project` -- same values, same int/float types,
same derived rules (identities, drawing numbers, georeference transform,
annotation texts), and the same first error for a broken file.

Skipped when the Rust CLI isn't built:
    cargo build --release --manifest-path rust-cli/Cargo.toml
"""

import json
import math
import subprocess
from pathlib import Path

import pytest

from cloud2section import project as P

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


def _f(v):
    """Python json.dumps writes NaN/inf as bare tokens; both sides use repr strings."""
    if isinstance(v, float) and not math.isfinite(v):
        return repr(v)
    if isinstance(v, list):
        return [_f(x) for x in v]
    if isinstance(v, dict):
        return {k: _f(x) for k, x in v.items()}
    return v


def _section(e):
    return {
        "name": e.name, "title": e.title, "points": _f(e.points),
        "slab_depth": _f(e.slab_depth), "cell_size": _f(e.cell_size),
        "n_voxel_layers": _f(e.n_voxel_layers), "render_mode": _f(e.render_mode),
        "point_size": _f(e.point_size), "cut_point_size": _f(e.cut_point_size),
        "w_front": _f(e.w_front), "w_back": _f(e.w_back),
        "clouds": e.clouds, "cloud_point_sizes": e.cloud_point_sizes,
        "include_layout": e.include_layout, "drawing_number": e.drawing_number,
        "building": e.building,
    }


def _plan(e):
    return {
        "name": e.name, "title": e.title, "z_bottom": _f(e.z_bottom), "z_top": _f(e.z_top),
        "cell_size": _f(e.cell_size), "n_voxel_layers": _f(e.n_voxel_layers),
        "render_mode": _f(e.render_mode), "point_size": _f(e.point_size),
        "clouds": e.clouds, "cloud_point_sizes": e.cloud_point_sizes,
        "include_layout": e.include_layout, "drawing_number": e.drawing_number,
        "building": e.building,
        "regions": [{"name": _f(r.name), "points": _f(r.points), "z_bottom": _f(r.z_bottom),
                     "z_top": _f(r.z_top), "angle_deg": _f(r.angle_deg)} for r in e.regions],
    }


def python_dump(path: Path) -> dict:
    try:
        p = P.load_project(path)
    except Exception as e:  # noqa: BLE001 -- the oracle's exact exception
        msg = str(e)
        return {"error": f"{type(e).__name__}: {msg}"}

    def t(g):
        tr = P.resolve_world_transform(p, g)
        return {"translate": _f(list(tr.translate)), "rotate_ccw_deg": _f(tr.rotate_ccw_deg)}

    wgs = None
    if p.origin_e is not None and p.origin_n is not None:
        wgs = _f(list(P.lv95_to_wgs84(p.origin_e, p.origin_n)))
    return {
        "name": _f(p.name),
        "clouds": [{"name": c.name, "path": str(c.path)} for c in p.clouds],
        "output_dir": str(p.output_dir),
        "cell_size": _f(p.cell_size), "slab_depth": _f(p.slab_depth),
        "n_voxel_layers": p.n_voxel_layers,
        "facades": [_section(e) for e in p.facades],
        "sections": [_section(e) for e in p.sections],
        "plans": [_plan(e) for e in p.plans],
        "render_mode": _f(p.render_mode), "point_size": p.point_size, "padding": _f(p.padding),
        "transparent_background": p.transparent_background,
        "dark_background": p.dark_background, "tile_big_png": p.tile_big_png,
        "page_template": p.page_template.name if p.page_template else None,
        **{k: _f(getattr(p, k)) for k in (
            "project_code", "project_street", "project_town", "owner_name",
            "owner_address1", "owner_address2", "owner_label", "project_title",
            "plan_type", "drawn_by", "drawn_date", "scale", "paper_size",
            "origin_e", "origin_n", "origin_elevation", "north_deg")},
        "drawing_numbers": P.compute_drawing_numbers(p),
        "duplicate_names": [[list(x) for x in g] for g in P.project_duplicate_names(p)],
        "origin_text_lines": P.origin_text_lines(p),
        "z0_altitude_text": P.z0_altitude_text(p),
        "transform_georef": t(True), "transform_local": t(False),
        "wgs84": wgs,
    }


def rust_dump(path: Path) -> dict:
    out = subprocess.run([str(BIN), "dump-project", str(path)], capture_output=True, text=True)
    assert out.returncode in (0, 1), out.stderr
    return json.loads(out.stdout)


def _strict_equal(a, b, where="$"):
    """Equality that also tells int from float and bool from int."""
    assert type(a) is type(b), f"{where}: {type(a).__name__} {a!r} vs {type(b).__name__} {b!r}"
    if isinstance(a, dict):
        assert list(a) == list(b), f"{where}: keys {list(a)} vs {list(b)}"
        for k in a:
            _strict_equal(a[k], b[k], f"{where}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), f"{where}: len {len(a)} vs {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            _strict_equal(x, y, f"{where}[{i}]")
    else:
        assert a == b, f"{where}: {a!r} vs {b!r}"


def _check(path: Path):
    _strict_equal(python_dump(path), rust_dump(path))


# ── Files written by the app's own writers (what real projects are) ──────

def test_cli_init_output(tmp_path):
    from click.testing import CliRunner
    from cloud2section.cli import main as cli_group
    out = tmp_path / "House.toml"
    res = CliRunner().invoke(cli_group, ["init", "My House", "cloud/scan.e57", "-o", str(out)])
    assert res.exit_code == 0, res.output
    _check(out)


def test_gui_written_project(tmp_path):
    """A full GUI-written project: every element kind, regions, overrides,
    georeference, per-element buildings sharing a name."""
    from cloud2section.gui_toml import _default_state, _write_toml
    st = _default_state()
    st["project"].update(name="GUI", project_code="ABC", origin_e=2600123.456,
                         origin_n=1200987.0, origin_elevation=456.2, north_deg=7.5)
    st["clouds"] = [{"name": "scan.e57", "path": "scan.e57"}, {"name": "roof", "path": "r.laz"}]
    st["facades"] = [
        {"name": "Nordfassade", "p1": [0.0, 0.0], "p2": [10.0, 0.0], "render_mode": "surface",
         "include_layout": True, "building": "House", "cloud_point_sizes": {"roof": 3}},
        {"name": "Nordfassade", "p1": [20.0, 0.0], "p2": [30.0, 0.0], "render_mode": "surface",
         "include_layout": True, "building": "Stall"},
    ]
    st["sections"] = [{"name": "A - A", "p1": [5.0, -1.0], "p2": [5.0, 9.0], "w_front": 2.0,
                       "w_back": 1.0, "include_layout": True, "cut_point_size": 0}]
    st["plans"] = [{"name": "EG", "z_bottom": 0.0, "z_top": 2.4, "include_layout": True,
                    "clouds": ["scan.e57"],
                    "regions": [{"name": "Anbau", "points": [[1.0, 1.0], [4.0, 3.0]],
                                 "z_bottom": 0.5, "z_top": 3.0, "angle_deg": 15.0}]}]
    path = tmp_path / "GUI.toml"
    _write_toml(st, path)
    _check(path)
    assert {f["name"] for f in rust_dump(path)["facades"]} == {"House Nordfassade", "Stall Nordfassade"}


# ── Generated cases (valid + broken) ─────────────────────────────────────

BASE = '''
[project]
name = "Test"
'''
CLOUD = '''
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
'''

CASES = {
    "minimal": BASE + CLOUD,
    "all_project_fields": '''
[project]
name = "Full"
output_dir = "out/../sections"
cell_size = 0.002
slab_depth = 1
n_voxel_layers = 32.9
render_mode = "surface"
point_size = 3
padding = 2
transparent_background = true
tile_big_png = 1
page_template = "<built-in>"
paper_size = "A1"
project_code = "MYH"
project_title = "Title"
project_street = "Bahnhofstrasse 1"
project_town = "8000 Zürich"
owner_name = "Jane"
owner_address1 = "a1"
owner_address2 = "a2"
owner_label = "Eigentümer"
plan_type = "Vorstudien"
drawn_by = "LC"
drawn_date = "07/07/2026"
scale = "1:50"
origin_e = 2753295.0175
origin_n = 1253821
origin_elevation = 600.5400
north_deg = -12.25
''' + CLOUD,
    "negative_lv95_and_tiny": BASE.replace('"Test"', '"N"') + 'origin_e = -1234.567\norigin_n = 0.004\norigin_elevation = -3.0\n' + CLOUD,
    "dark_explicit_false": BASE + "transparent_background = true\ndark_background = false\n" + CLOUD,
    "legacy_las_file": BASE + 'las_file = "cloud/old scan.E57"\n',
    "empty_clouds_falls_back_to_las_file": BASE + 'las_file = "x.las"\nclouds = []\n',
    "elements": BASE + CLOUD + '''
[[clouds]]
name = "photo"
path = "photo.e57"

[[facades]]
name = "Nord"
points = [[0, 0], [10.5, 0]]
render_mode = "surface"
clouds = ["photo"]
cloud_point_sizes = { lidar = 3, photo = 1 }
include_layout = true
building = "Haus"
w_front = 1
slab_depth = 0.2

[[facades]]
name = "Nord"
points = [[0, 5], [10, 5, 99]]
building = "Stall"
include_layout = "yes"
drawing_number = 210.7

[[facades]]
name = "N-o_r d"
points = [[1, 1], [2, 2]]

[[sections]]
name = "A - A"
points = [[5.0, 0.0], [5.0, 12.0]]
w_back = 0.5
cut_point_size = 0
include_layout = true

[[sections]]
name = "B - B"
points = [[1e-5, 1e16], [-0.0, 3]]
drawing_number = "305"

[[plans]]
name = "EG"
z_bottom = 0
z_top = 2.5
include_layout = true
cell_size = 0.01
regions = [
  { name = "wing", points = [[1, 2], [5, 8]], z_bottom = 0, z_top = 3.5, angle_deg = 20 },
  { name = 7, points = [[1.5, 2], [5, 8.25]], z_bottom = -1, z_top = 0 },
]

[[plans]]
name = "OG"
z_bottom = 2.5
z_top = 5
include_layout = false
building = "  "
''',
    # ---- broken files: same first error as Python ----
    "err_no_project": CLOUD,
    "err_no_name": "[project]\n" + CLOUD,
    "err_no_clouds": BASE,
    "err_bad_suffix": BASE + '[[clouds]]\nname = "a"\npath = "scan.ply"\n',
    "err_dup_clouds": BASE + CLOUD + CLOUD,
    "err_points_count": BASE + CLOUD + '[[facades]]\nname = "F"\npoints = [[0, 0], [1, 1], [2, 2.5]]\n',
    "err_points_short": BASE + CLOUD + '[[sections]]\nname = "S"\npoints = [[0, 0], [1]]\n',
    "err_points_missing": BASE + CLOUD + '[[sections]]\nname = "S"\n',
    "err_bad_clouds_field": BASE + CLOUD + '[[facades]]\nname = "F"\npoints = [[0, 0], [1, 1]]\nclouds = []\n',
    "err_unknown_cloud": BASE + CLOUD + '[[facades]]\nname = "F"\npoints = [[0, 0], [1, 1]]\nclouds = ["x", "lidar", "b"]\n',
    "err_unknown_size_cloud": BASE + CLOUD + '[[plans]]\nname = "P"\nz_bottom = 0\nz_top = 1\ncloud_point_sizes = { zz = 2 }\n',
    "err_size_below_one": BASE + CLOUD + '[[plans]]\nname = "P"\nz_bottom = 0\nz_top = 1\ncloud_point_sizes = { lidar = 0 }\n',
    "err_sizes_not_table": BASE + CLOUD + '[[plans]]\nname = "P"\nz_bottom = 0\nz_top = 1\ncloud_point_sizes = 3\n',
    "err_plan_z": BASE + CLOUD + '[[plans]]\nname = "P"\nz_bottom = 3\nz_top = 2.5\n',
    "err_region_z": BASE + CLOUD + '[[plans]]\nname = "P"\nz_bottom = 0\nz_top = 3\n[[plans.regions]]\nname = "r"\npoints = [[0, 0], [1, 1]]\nz_bottom = 2\nz_top = 2\n',
    "err_bad_float": BASE + 'cell_size = "abc"\n' + CLOUD,
    "err_bad_int": BASE + 'n_voxel_layers = "6.5"\n' + CLOUD,
    "err_toml_syntax": "[project\nname = 1\n",
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_generated_case(tmp_path, case):
    path = tmp_path / "sub" / f"{case}.toml"
    path.parent.mkdir()
    path.write_text(CASES[case])
    py, rs = python_dump(path), rust_dump(path)
    if case == "err_toml_syntax":   # parser wording differs; both must refuse
        assert py["error"].startswith("TOMLDecodeError") and rs["error"].startswith("TOMLDecodeError")
        return
    if case.startswith("err_"):
        assert "error" in py, f"oracle accepted {case}"
    _strict_equal(py, rs)


def test_symlinked_cloud_path_resolves_like_python(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "scan.laz").touch()
    (tmp_path / "link").symlink_to(real)
    path = tmp_path / "p.toml"
    path.write_text(BASE + '[[clouds]]\nname = "a"\npath = "link/../link/scan.laz"\n')
    _check(path)


def test_float_repr_matches_python():
    """`pyval::py_float_repr` (used for every float in sections.json and the
    macro) vs Python's repr: random doubles of every magnitude, plus dyadic
    values whose 17-digit form is an exact decimal tie (Python rounds those
    half-to-even; Rust's shortest formatter alone rounds up)."""
    import struct
    import numpy as np
    rng = np.random.default_rng(7)
    vals = list(rng.uniform(-1e5, 1e5, 40000)) + list(rng.normal(0, 1, 20000))
    vals += list(10.0 ** rng.uniform(-30, 30, 20000) * rng.choice([-1, 1], 20000))
    vals += [k / 2 ** 13 + m for k in range(1, 8192, 7) for m in (0.0, 19992.0, 3e5, 12345678.0)]
    vals += [0.1, 1e16, 1e-5, 5e-324, 1.7976931348623157e308, 2.5, 0.0, -0.0, 123456789012345680.0]
    hexes = "\n".join(struct.pack(">d", float(v)).hex() for v in vals)
    out = subprocess.run([str(BIN), "_repr"], input=hexes, capture_output=True, text=True, check=True)
    got = out.stdout.splitlines()
    bad = [(repr(float(v)), g) for v, g in zip(vals, got) if repr(float(v)) != g]
    assert not bad, bad[:10]
