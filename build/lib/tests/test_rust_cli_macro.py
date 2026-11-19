"""Stage 2 oracle test: `c2s render-macro` must emit byte-identical .FCMacro
text to `cloud2section.freecad_macro.render_macro` -- the pinned goldens
(proj=None) and full projects (print pages, georeference, shared names on
different buildings, section markers, both paper sizes). Skipped when
rust-cli isn't built."""

import json
import subprocess
from pathlib import Path

import pytest

from cloud2section import freecad_macro as FM
from cloud2section.layout import load_layout
from cloud2section.project import bundled_template_path, load_project

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
DATA = ROOT / "tests" / "data"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


def _rust(meta_path, toml=None, variants=None):
    cmd = [str(BIN), "render-macro", str(meta_path),
           "--resources", str(bundled_template_path().parent)]
    if toml:
        cmd += ["--toml", str(toml)]
    if variants:
        cmd += ["--variants", variants["plan"], variants["other"]]
    out = subprocess.run(cmd, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout


@pytest.mark.parametrize("suffix", ["", "_noplans", "_novert"])
def test_goldens(suffix):
    golden = (DATA / f"golden{suffix}.FCMacro").read_text(encoding="utf-8")
    assert _rust(DATA / f"layout_fixture{suffix}.json") == golden


PROJECTS = {
    "pages_a3": '''
[project]
name = "Test House"
page_template = "<built-in>"
project_code = "MYH"
project_title = "Test House Title"
project_street = "Bahnhofstrasse 1"
project_town = "8000 Zürich"
owner_name = "Jane O'Doe"
owner_address1 = "Seestrasse 2"
owner_address2 = "8001 Zürich"
owner_label = "Eigentümer"
plan_type = "Vorstudien"
drawn_by = "LC"
drawn_date = "07/07/2026"
[[clouds]]
name = "a"
path = "a.laz"
[[facades]]
name = "nord"
points = [[0, 0], [10, 0]]
include_layout = true
building = "Haus A"
[[sections]]
name = "AA"
points = [[2, -1], [2, 9]]
include_layout = true
[[plans]]
name = "EG"
z_bottom = 0
z_top = 3
include_layout = true
[[plans]]
name = "1. OG"
z_bottom = 3
z_top = 6
''',
    "pages_a1_georef_1to50": '''
[project]
name = "Geo"
page_template = "<built-in>"
paper_size = "A1"
scale = "1:50"
origin_e = 2753295.0175
origin_n = 1253821.5
origin_elevation = 600.54
north_deg = 12.5
tile_big_png = true
[[clouds]]
name = "a"
path = "a.e57"
[[facades]]
name = "nord"
points = [[0, 0], [10, 0]]
[[sections]]
name = "AA"
points = [[2, -1], [2, 9]]
include_layout = true
drawing_number = 333
[[plans]]
name = "EG"
z_bottom = 0
z_top = 3
include_layout = true
building = "Stall"
[[plans]]
name = "1. OG"
z_bottom = 3
z_top = 6
include_layout = true
''',
    "no_pages_georef_only": '''
[project]
name = "NoPages"
origin_elevation = 456.2
north_deg = -360.0
project_code = 42
[[clouds]]
name = "a"
path = "a.laz"
''',
}


def _section_meta(tmp_path):
    """The fixture with "A - A"/"B - B" sections (letter tags) at angles that
    exercise every tag-offset branch, so the plan markers get checked."""
    meta = json.loads((DATA / "layout_fixture.json").read_text())
    base = next(i for i in meta["images"] if i["type"] == "section")
    for name, p1, p2 in (("Schnitt A - A", [2.0, -1.0], [2.0, 9.0]),
                         ("B - B", [9.0, 3.0], [-1.0, 3.5]),
                         ("C-C", [0.0, 8.0], [7.0, 1.0])):
        meta["images"].append({**base, "name": name, "p1_xy": p1, "p2_xy": p2})
    p = tmp_path / "sections.json"
    p.write_text(json.dumps(meta))
    return p


@pytest.mark.parametrize("case", sorted(PROJECTS))
@pytest.mark.parametrize("with_variants", [False, True])
def test_projects(tmp_path, case, with_variants):
    toml = tmp_path / "p.toml"
    text = PROJECTS[case]
    if case != "no_pages_georef_only":
        text += '''
[[sections]]
name = "Schnitt A - A"
points = [[2, -1], [2, 9]]
include_layout = true
[[sections]]
name = "B - B"
points = [[9, 3], [-1, 3.5]]
include_layout = true
[[sections]]
name = "C-C"
points = [[0, 8], [7, 1]]
'''
    toml.write_text(text)
    proj = load_project(toml)
    meta_path = _section_meta(tmp_path)
    variants = {"plan": "/x/tpl_plan.svg", "other": "/x/tpl_elev.svg"} if with_variants else None
    want = FM.render_macro(load_layout(meta_path), proj=proj, template_variants=variants)
    got = _rust(meta_path, toml, variants)
    if got != want:
        import difflib
        diff = "".join(list(difflib.unified_diff(want.splitlines(True), got.splitlines(True), "python", "rust"))[:40])
        pytest.fail("macro differs:\n" + diff)
