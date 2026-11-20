"""Stage 2 oracle test: the Rust port of `template_svg.derive_page_templates`
(`c2s derive-templates`). Bar (user decision 2026-11-20): the same PARSED
SVG content, not byte-identical XML -- both outputs are parsed with
ElementTree (which drops comments) and compared as trees, ignoring
whitespace-only text between elements. Warnings must match exactly, except
the parser's own error text. Skipped when rust-cli isn't built."""

import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from cloud2section.template_svg import derive_page_templates

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
RES = ROOT / "cloud2section" / "resources"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


def _canon(el):
    return (el.tag, sorted(el.attrib.items()), (el.text or "").strip(),
            [_canon(c) for c in el], (el.tail or "").strip())


def _tree(path):
    return _canon(ET.parse(str(path)).getroot())


def _both(tmp_path, template, scale, north):
    py_out, rs_out = tmp_path / "py", tmp_path / "rs"
    py_paths, py_warn = derive_page_templates(template, py_out, scale, north)
    out = subprocess.run([str(BIN), "derive-templates", str(template), str(rs_out), scale, repr(north)],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    rs = json.loads(out.stdout)
    return py_paths, py_warn, rs


def _check(tmp_path, template, scale, north, parse_error=False):
    py_paths, py_warn, rs = _both(tmp_path, template, scale, north)
    if parse_error:
        assert len(rs["warnings"]) == len(py_warn) == 1
        assert rs["warnings"][0].startswith("template not parseable as SVG (")
        assert py_warn[0].startswith("template not parseable as SVG (")
    else:
        assert rs["warnings"] == py_warn
    for kind in ("plan", "other"):
        py_p, rs_p = Path(py_paths[kind]), Path(rs[kind])
        if py_p == Path(template):
            assert rs_p == py_p       # passthrough
            continue
        assert rs_p.name == py_p.name
        assert _tree(rs_p) == _tree(py_p), kind


@pytest.mark.parametrize("paper", ["A3", "A1"])
@pytest.mark.parametrize("scale", ["1:50", "1:100", "1:20"])
@pytest.mark.parametrize("north", [0.0, 33.5, -90.0, 360.0, 1e-7, 271.123456789, 123456789.5])
def test_bundled_templates(tmp_path, paper, scale, north):
    _check(tmp_path, RES / f"ScanArc_Template_{paper}.svg", scale, north)


SVG = '<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" xmlns:freecad="https://www.freecad.org/wiki/index.php?title=Svg_Namespace" width="420mm" height="297mm">\n{body}\n</svg>\n'
SYNTH = {
    "no_ids": '<g id="Other"><text freecad:editable="X">a</text></g>',
    "north_without_transform": '<!-- c --><g id="NorthSign"><path id="Wire001" d="M 0,0 L 10,5 l 2 2 H 20 v -3 Z"/><path id="Wire002" transform="translate(5,5) scale(2)" d="m 1 1 h 3 V 9"/></g><g id="Block_Scale_bar_50"/><g id="Block_Scale_bar_100"/>',
    "north_with_transform_nested_bar": '<g id="NorthSign" transform="matrix(1,0,0,1,3,4) rotate(10 1 1)"><g id="Block_Scale_bar_50"><rect/></g><g transform="rotate(30)"><path id="Wire001" d="M -1e1,.5 L 3.25E+0 -4"/></g></g><g id="Block_Scale_bar_100"/>',
    "north_without_needles": '<g id="NorthSign" transform="translate(1,2)"><path id="Other" d="M 0 0 L 1 1"/></g>',
    "deep_bar": '<g><g><g id="Block_Scale_bar_100"><text>100</text></g></g></g><g id="Block_Scale_bar_50">x</g>',
}


@pytest.mark.parametrize("case", sorted(SYNTH))
@pytest.mark.parametrize("north", [0.0, 45.0])
def test_synthetic_templates(tmp_path, case, north):
    t = tmp_path / f"{case}.svg"
    t.write_text(SVG.format(body=SYNTH[case]))
    _check(tmp_path, t, "1:100", north)


def test_missing_template(tmp_path):
    _check(tmp_path, tmp_path / "nope.svg", "1:100", 10.0)


def test_unparseable_template(tmp_path):
    t = tmp_path / "bad.svg"
    t.write_text("<svg><g></svg>")
    _check(tmp_path, t, "1:100", 10.0, parse_error=True)
