"""Stage 2 oracle test: whole commands. `c2s info` / `c2s export macro` /
`c2s export images` must behave like `cloud2section info|export ...` on the
same project folder: same stdout/stderr, same macro bytes, same persisted
sections.json bytes (sticky anchors), the same title-block variant SVGs
(parsed -- see test_rust_cli_template_svg.py) and the same copied images.
Each command runs Python first, the outputs are snapshotted, the folder is
reset, then Rust runs in the very same paths. Skipped when rust-cli isn't
built."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cloud2section.project import load_project
from test_rust_cli_macro import PROJECTS, _section_meta
from test_rust_cli_template_svg import _tree

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")

EXTRA_SECTIONS = '''
[[sections]]
name = "Schnitt A - A"
points = [[2, -1], [2, 9]]
include_layout = true
[[sections]]
name = "B - B"
points = [[9, 3], [-1, 3.5]]
include_layout = true
'''


def _run(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def _py(args, cwd):
    return _run([sys.executable, "-m", "cloud2section", *args], cwd)


def _rs(args, cwd):
    return _run([str(BIN), *args], cwd)


def _snapshot(d):
    return {p.relative_to(d): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def _project(tmp_path, case, with_meta=True):
    d = tmp_path / "proj"
    d.mkdir()
    (d / "p.toml").write_text(PROJECTS[case] + (EXTRA_SECTIONS if case != "no_pages_georef_only" else ""))
    if with_meta:
        out = load_project(d / "p.toml").output_dir
        out.mkdir()
        shutil.move(_section_meta(tmp_path), out / "sections.json")
    return d


def _compare(d, args, ok=True):
    before = _snapshot(d)
    py = _py(args, d)
    py_files = _snapshot(d)
    shutil.rmtree(d)
    d.mkdir()
    for rel, data in before.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
    rs = _rs(args, d)
    rs_files = _snapshot(d)
    assert (py[0] == 0) == ok, py
    assert rs[0] == py[0], (py, rs)
    assert rs[1] == py[1]
    if py[0] == 0:
        assert rs[2] == py[2]
    else:
        assert rs[2].splitlines()[-1] == py[2].splitlines()[-1]
    assert sorted(rs_files) == sorted(py_files)
    for rel in py_files:
        if rel.suffix == ".svg":
            assert _tree(d / rel) == _tree_bytes(py_files[rel], d / rel), rel
        elif rel.suffix == ".png" and rs_files[rel] != py_files[rel]:
            _same_pixels(py_files[rel], rs_files[rel], rel)
        else:
            assert rs_files[rel] == py_files[rel], rel
    return py_files


def _same_pixels(a, b, rel):
    """PNG sidecars: same mode, pixels and text chunks (zlib bytes differ)."""
    import io
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(a)) as x, Image.open(io.BytesIO(b)) as y:
        assert x.mode == y.mode, rel
        assert np.array_equal(np.asarray(x), np.asarray(y)), rel
        assert x.text == y.text, rel


def _tree_bytes(data, like):
    tmp = like.with_suffix(".py.svgtmp")
    tmp.write_bytes(data)
    try:
        return _tree(tmp)
    finally:
        tmp.unlink()


@pytest.mark.parametrize("case", sorted(PROJECTS))
def test_export_macro(tmp_path, case):
    d = _project(tmp_path, case)
    files = _compare(d, ["export", "macro", "p.toml"])
    assert "layout" in json.loads(files[Path("output/sections.json")])
    # second export: anchors already pinned -> sections.json left alone
    _compare(d, ["export", "macro", "p.toml", "-o", "other.FCMacro"])


def test_export_macro_without_sections_json(tmp_path):
    d = _project(tmp_path, "pages_a3", with_meta=False)
    _compare(d, ["export", "macro", "p.toml"], ok=False)


@pytest.mark.parametrize("case", sorted(PROJECTS))
def test_info(tmp_path, case):
    _compare(_project(tmp_path, case), ["info", "p.toml"])


def test_export_images(tmp_path):
    d = _project(tmp_path, "pages_a3")
    meta_p = d / "output" / "sections.json"
    meta = json.loads(meta_p.read_text())
    for i, img in enumerate(meta["images"]):
        f = d / "output" / f"img{i}.png"
        if i % 2 == 0:
            f.write_bytes(b"\x89PNG fake %d" % i)
        img["filepath"] = str(f)
    meta_p.write_text(json.dumps(meta))
    _compare(d, ["export", "images", "p.toml"])


@pytest.mark.parametrize("case", ["pages_a3", "pages_a1_georef_1to50"])   # tiles off / on
def test_export_macro_oversized_image(tmp_path, case):
    """An over-CAD-budget render: Python and Rust write the same tile crops
    (tile_big_png) or `_cadview` downsample, and the same macro."""
    from test_rust_cli_cadimage import _big
    d = _project(tmp_path, case)
    meta_p = load_project(d / "p.toml").output_dir / "sections.json"
    meta = json.loads(meta_p.read_text())
    big = _big(meta_p.parent / "nord.png", "RGB", 5200, 5000, seed=3)   # > 96 MiB decoded
    meta["images"][0]["filepath"] = str(big)
    meta_p.write_text(json.dumps(meta))
    files = _compare(d, ["export", "macro", "p.toml"])
    assert any("_cad" in p.name for p in files)


@pytest.mark.parametrize("args", [
    ["init", "Haus Müller", "cloud/scan 1.laz"],
    ["init", "O'Neil \\\"x\\\"", "x.e57", "-o", "custom.toml"],
])
def test_init(tmp_path, args):
    d = tmp_path / "proj"
    d.mkdir()
    _compare(d, args)


@pytest.mark.parametrize("name", ["Nord", "A - A", "nope"])
def test_probe(tmp_path, name):
    from _blas_guard import require_dev_blas_order
    require_dev_blas_order()        # in-slab counts depend on BLAS rounding
    from test_rust_cli_run import _write_project
    d = tmp_path / "proj"
    _write_project(d)
    _compare(d, ["probe", "p.toml", name], ok=(name != "nope"))
