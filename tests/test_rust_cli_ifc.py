"""`c2s export ifc` vs the Python exporter: the same IFC content when read
back (GlobalIds, entity numbers and the file header differ), and the Rust file
passes `ifcopenshell.validate` with no findings. Skipped when rust-cli isn't
built."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import ifcopenshell
import ifcopenshell.validate
import pytest

from cloud2section.project import load_project
from test_rust_cli_commands import _project, _run, _snapshot
from test_rust_cli_macro import PROJECTS

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")

# attribute sets with no meaningful order (Python fills them from sets)
UNORDERED = {"RelatedElements", "RelatedObjects"}


def _tree(v, attr=None, stack=()):
    """An entity as plain nested data, references followed, GlobalIds dropped."""
    if isinstance(v, ifcopenshell.entity_instance):
        if v.id() in stack:
            return ("cycle", v.is_a())
        st = stack + (v.id(),) if v.id() else stack
        return (v.is_a(), tuple((k, _tree(x, k, st)) for k, x in v.get_info(recursive=False).items()
                                if k not in ("id", "type", "GlobalId")))
    if isinstance(v, (tuple, list)):
        items = [_tree(x, None, stack) for x in v]
        return tuple(sorted(items, key=repr) if attr in UNORDERED else items)
    return v


def _axes(f):
    """The default axes of a plain placement may be written or left out: same
    thing in IFC. Normalise by filling them in."""
    for e in f.by_type("IfcAxis2Placement3D"):
        if e.Axis is None:
            e.Axis = f.create_entity("IfcDirection", (0.0, 0.0, 1.0))
            e.RefDirection = f.create_entity("IfcDirection", (1.0, 0.0, 0.0))


def _content(path):
    f = ifcopenshell.open(str(path))
    _axes(f)
    roots = [e for e in f if not f.get_inverse(e) or e.is_a("IfcRoot")]
    return f.schema, sorted((_tree(e) for e in roots), key=repr)


def _findings(path):
    log = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(ifcopenshell.open(str(path)), log, express_rules=True)
    return log.statements


def _compare(d, args=("export", "ifc", "p.toml"), out="Test_House.ifc"):
    before = _snapshot(d)
    py = _run([sys.executable, "-m", "cloud2section", *args], d)
    assert py[0] == 0, py[2]
    py_files = _snapshot(d)
    produced = [r for r in py_files if r.suffix == ".ifc"]
    assert produced
    want = {r: _content(d / r) for r in produced}
    for c in d.iterdir():
        shutil.rmtree(c) if c.is_dir() else c.unlink()
    for r, data in before.items():
        (d / r).parent.mkdir(parents=True, exist_ok=True)
        (d / r).write_bytes(data)
    rs = _run([str(BIN), *args], d)
    assert rs == py
    rs_files = _snapshot(d)
    assert sorted(rs_files) == sorted(py_files)
    for r in produced:
        assert _content(d / r) == want[r]
        assert _findings(d / r) == []
    return d / produced[0]


@pytest.mark.parametrize("case", sorted(PROJECTS))
def test_export_ifc(tmp_path, case):
    _compare(_project(tmp_path, case))


def test_export_ifc_custom_output(tmp_path):
    d = _project(tmp_path, "pages_a1_georef_1to50")
    (d / "sub").mkdir()
    (d / "sub" / "keep").write_text("")       # the reset drops empty folders
    _compare(d, ("export", "ifc", "p.toml", "-o", "sub/x.ifc"))


@pytest.mark.parametrize("case", ["pages_a3", "pages_a1_georef_1to50"])   # tiles off / on
def test_export_ifc_oversized_and_non_ascii(tmp_path, case):
    from test_rust_cli_cadimage import _big
    d = _project(tmp_path, case)
    meta_p = load_project(d / "p.toml").output_dir / "sections.json"
    meta = json.loads(meta_p.read_text())
    meta["images"][0]["filepath"] = str(_big(meta_p.parent / "Süd 'x'.png", "RGB", 5200, 5000, seed=3))
    meta["images"][1]["name"] = "Süd 'B' \\ 東 😀"
    meta["project"] = "Haus Zürich"
    meta_p.write_text(json.dumps(meta))
    _compare(d)


@pytest.mark.parametrize("geo", ["north_deg = -33.3", "origin_elevation = 432.1",
                                 "origin_e = 2600000.0\norigin_n = 1200000.0",
                                 "north_deg = 360.0"])
def test_export_ifc_partial_georeference(tmp_path, geo):
    d = _project(tmp_path, "pages_a3")
    p = d / "p.toml"
    p.write_text(p.read_text().replace("[project]\n", f"[project]\n{geo}\n", 1))
    _compare(d)


def test_comparison_notices_a_difference(tmp_path):
    d = _project(tmp_path, "pages_a3")
    f = _compare(d)
    a = _content(f)
    f.write_text(f.read_text().replace("'MODULATE'", "'BLEND'", 1))
    assert _content(f) != a
