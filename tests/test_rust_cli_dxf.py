"""Stage 2 oracle test: `c2s export dxf` vs `cloud2section export dxf`.
Bar (user decision 2026-11-20): the same drawing content, not identical
bytes (handles, GUIDs and timestamps differ). Both outputs are read back
with ezdxf and compared entity by entity (type, layer, geometry, text,
image definition + clipping), plus the layer table and units; the Rust
files must also pass ezdxf's audit with no errors. Skipped when rust-cli
isn't built."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import ezdxf
import pytest

from cloud2section.project import load_project
from test_rust_cli_commands import _project, _snapshot
from test_rust_cli_macro import PROJECTS

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


def _content(path):
    doc = ezdxf.readfile(str(path))
    layers = [l.dxf.name for l in doc.layers]
    ents = []
    for e in doc.modelspace():
        t = e.dxftype()
        rec = [t, e.dxf.layer]
        if t == "LINE":
            rec += [tuple(e.dxf.start), tuple(e.dxf.end), e.dxf.get("lineweight")]
        elif t == "POINT":
            rec += [tuple(e.dxf.location)]
        elif t == "MTEXT":
            rec += [tuple(e.dxf.insert), e.dxf.char_height, e.dxf.attachment_point, e.text]
        elif t == "IMAGE":
            d = e.image_def
            rec += [tuple(e.dxf.insert), tuple(e.dxf.u_pixel), tuple(e.dxf.v_pixel),
                    tuple(e.dxf.image_size), e.dxf.flags, e.dxf.clipping,
                    [tuple(v) for v in e.boundary_path], d.dxf.filename, tuple(d.dxf.image_size)]
        else:
            rec += ["unexpected"]
        ents.append(rec)
    return {"units": doc.header.get("$INSUNITS"), "layers": layers, "entities": ents,
            "version": doc.dxfversion}


def _audit_errors(path):
    doc = ezdxf.readfile(str(path))
    return [str(x) for x in doc.audit().errors]


def _run(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def _compare_dxf(d, args):
    before = _snapshot(d)
    py = _run([sys.executable, "-m", "cloud2section", *args], d)
    assert py[0] == 0, py[2]
    py_files = _snapshot(d)
    py_dxf = {rel: _content(d / rel) for rel in py_files if rel.suffix == ".dxf"}
    for child in d.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for rel, data in before.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    rs = _run([str(BIN), *args], d)
    assert rs[0] == 0, rs[2]
    assert rs[1] == py[1]
    assert rs[2] == py[2]
    rs_files = _snapshot(d)
    assert sorted(rs_files) == sorted(py_files)
    for rel, want in py_dxf.items():
        assert _content(d / rel) == want, rel
        assert _audit_errors(d / rel) == []
    assert py_dxf, "no DXF written"
    return py_dxf


@pytest.mark.parametrize("case", sorted(PROJECTS))
def test_export_dxf(tmp_path, case):
    d = _project(tmp_path, case)
    files = _compare_dxf(d, ["export", "dxf", "p.toml"])
    assert len(files) > 1                     # sheet + per-element files


def test_export_dxf_no_split_custom_output(tmp_path):
    d = _project(tmp_path, "pages_a1_georef_1to50")
    files = _compare_dxf(d, ["export", "dxf", "p.toml", "--no-split", "-o", "sheet.dxf"])
    assert list(files) == [Path("sheet.dxf")]


@pytest.mark.parametrize("case", ["pages_a3", "pages_a1_georef_1to50"])   # tiles off / on
def test_export_dxf_real_and_oversized_images(tmp_path, case):
    from test_rust_cli_cadimage import _big
    d = _project(tmp_path, case)
    meta_p = load_project(d / "p.toml").output_dir / "sections.json"
    meta = json.loads(meta_p.read_text())
    meta["images"][0]["filepath"] = str(_big(meta_p.parent / "nord.png", "RGB", 5200, 5000, seed=3))
    meta["images"][1]["filepath"] = str(_big(meta_p.parent / "small.png", "L", 300, 200, seed=4))
    meta_p.write_text(json.dumps(meta))
    _compare_dxf(d, ["export", "dxf", "p.toml"])


def test_rust_dxf_opens_like_python_sheet_structurally(tmp_path):
    """Belt and braces: the Rust sheet has the same section/table layout as
    an ezdxf file (so CADs that are stricter than ezdxf see the familiar
    structure) -- same object types in OBJECTS, same CLASSES."""
    d = _project(tmp_path, "pages_a3")
    _run([str(BIN), "export", "dxf", "p.toml", "--no-split", "-o", "rs.dxf"], d)
    _run([sys.executable, "-m", "cloud2section", "export", "dxf", "p.toml", "--no-split", "-o", "py.dxf"], d)
    kinds = lambda p: sorted(o.dxftype() for o in ezdxf.readfile(str(p)).objects)  # noqa: E731
    assert kinds(d / "rs.dxf") == kinds(d / "py.dxf")
    classes = lambda p: sorted(c.dxf.name for c in ezdxf.readfile(str(p)).classes)  # noqa: E731
    assert classes(d / "rs.dxf") == classes(d / "py.dxf")
