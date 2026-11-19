"""DXF export tests: structure readback via ezdxf + CLI end-to-end."""

import json
import shutil
from pathlib import Path

import ezdxf
import pytest
from click.testing import CliRunner
from PIL import Image

import cloud2section.layout as layout_mod
from cloud2section.cli import main as cli_main
from cloud2section.dxf_export import (
    write_dxf, write_dxf_split, _sanitize_layer, _layer_names,
)
from cloud2section.layout import load_layout, _decoded_bytes

DATA = Path(__file__).parent / "data"


def test_decoded_bytes_by_mode():
    # LA (transparent xray) is 2 bytes/px, distinct from L's 1 and RGB/RGBA's 4 --
    # a bug here would under- or over-estimate the CAD decode budget for
    # transparent renders specifically.
    assert _decoded_bytes((10, 10), "L") == 100
    assert _decoded_bytes((10, 10), "LA") == 200
    assert _decoded_bytes((10, 10), "RGB") == 400
    assert _decoded_bytes((10, 10), "RGBA") == 400


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """Tmp project: sections/ with tiny real PNGs + a sections.json whose
    filepaths point at them (rewritten from the shared layout fixture)."""
    sections = tmp_path / "sections"
    sections.mkdir()
    meta = json.loads((DATA / "layout_fixture.json").read_text())
    for img in meta["images"]:
        png = sections / (Path(img["filepath"]).name)
        Image.new("RGB", (4, 3), "white").save(png)
        img["filepath"] = str(png)
    (sections / "sections.json").write_text(json.dumps(meta), encoding="utf-8")
    return tmp_path


def _write(project_dir: Path) -> tuple[Path, list[str]]:
    layout = load_layout(project_dir / "sections" / "sections.json")
    dxf_path = project_dir / "Test_House.dxf"
    warnings = write_dxf(layout, dxf_path)
    return dxf_path, warnings


def test_dxf_structure(project_dir):
    dxf_path, warnings = _write(project_dir)
    assert warnings == []
    doc = ezdxf.readfile(dxf_path)
    assert doc.dxfversion == "AC1024"          # R2010
    assert doc.header["$INSUNITS"] == 4        # millimetres

    layer_names = {ly.dxf.name for ly in doc.layers}
    for expected in ("nord", "AA", "EG", "1. OG", "Z0"):
        assert expected in layer_names

    msp = doc.modelspace()
    images = msp.query("IMAGE")
    lines = msp.query("LINE")
    points = msp.query("POINT")
    assert len(images) == 4                    # one per element
    # 4 datum-cross lines per element + 1 section line per vertical + 1 Z0
    assert len(lines) == 4 * 4 + 2 + 1
    assert len(points) == 2 * 4                # datum centre snap points


def test_dxf_accepts_transparent_la_mode_png(project_dir):
    """A transparent_background project renders 'LA' (xray) / 'RGBA'
    (surface) PNGs instead of 'L'/'RGB' -- write_dxf must handle those
    without crashing, same as any other image."""
    png = project_dir / "sections" / "nord.png"
    Image.new("LA", (4, 3), (255, 128)).save(png)
    dxf_path, warnings = _write(project_dir)
    assert warnings == []
    doc = ezdxf.readfile(dxf_path)
    assert len(doc.modelspace().query("IMAGE")) == 4


def test_dxf_image_placement_and_relative_path(project_dir):
    dxf_path, _ = _write(project_dir)
    doc = ezdxf.readfile(dxf_path)
    layout = load_layout(project_dir / "sections" / "sections.json")
    eg = next(el for el in layout.elements if el.name == "EG")

    img = next(i for i in doc.modelspace().query("IMAGE")
               if i.dxf.layer == "EG")
    assert img.dxf.insert.x == pytest.approx(eg.image.cx - eg.image.xsize / 2)
    assert img.dxf.insert.y == pytest.approx(eg.image.cy - eg.image.ysize / 2)
    # displayed size = u_pixel_size * image_size_in_pixels
    shown_w = img.dxf.u_pixel.magnitude * img.dxf.image_size.x
    shown_h = img.dxf.v_pixel.magnitude * img.dxf.image_size.y
    assert shown_w == pytest.approx(eg.image.xsize)
    assert shown_h == pytest.approx(eg.image.ysize)
    assert img.image_def.dxf.filename == "sections/EG.png"


def test_dxf_missing_png_warns_but_writes(project_dir):
    (project_dir / "sections" / "nord.png").unlink()
    dxf_path, warnings = _write(project_dir)
    assert len(warnings) == 1 and "nord" in warnings[0]
    doc = ezdxf.readfile(dxf_path)
    assert len(doc.modelspace().query("IMAGE")) == 4


def test_sanitize_layer():
    assert _sanitize_layer("a/b:c") == "a_b_c"
    assert _sanitize_layer("  ") == "Layer"
    assert _sanitize_layer("EG") == "EG"


def test_layer_dedup(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    names = _layer_names(layout)
    assert len(set(v.lower() for v in names.values())) == len(names)


def test_dxf_split_per_element(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    written, warnings = write_dxf_split(layout, project_dir / "sections")
    assert warnings == []
    names = {p.name for p in written}
    assert names == {"nord.dxf", "AA.dxf", "EG.dxf", "1. OG.dxf"}

    # Vertical: element-local frame — image lower-left at (u_min, v_min) mm,
    # basename image reference, local Z0 line at Y=0.
    doc = ezdxf.readfile(project_dir / "sections" / "nord.dxf")
    msp = doc.modelspace()
    img = msp.query("IMAGE")[0]
    assert img.image_def.dxf.filename == "nord.png"
    assert img.dxf.insert.x == pytest.approx(-1.0 * 1000)   # u_min_m
    assert img.dxf.insert.y == pytest.approx(-0.5 * 1000)   # v_min_m
    z0 = [l for l in msp.query("LINE") if l.dxf.layer == "Z0"]
    assert len(z0) == 1
    assert z0[0].dxf.start.y == pytest.approx(0.0)
    # |A-B| preserved in the local frame
    import math
    lay_el = next(e for e in layout.elements if e.name == "nord")
    sheet = math.hypot(lay_el.datum_a.cx - lay_el.datum_b.cx,
                       lay_el.datum_a.cy - lay_el.datum_b.cy)
    pts = msp.query("POINT")
    local = math.hypot(pts[0].dxf.location.x - pts[1].dxf.location.x,
                       pts[0].dxf.location.y - pts[1].dxf.location.y)
    assert local == pytest.approx(sheet)

    # Plan: keeps real-world XY (no translation), no Z0 layer.
    doc = ezdxf.readfile(project_dir / "sections" / "EG.dxf")
    img = doc.modelspace().query("IMAGE")[0]
    eg = next(e for e in layout.elements if e.name == "EG")
    assert img.dxf.insert.x == pytest.approx(eg.image.cx - eg.image.xsize / 2)
    assert "Z0" not in {ly.dxf.name for ly in doc.layers}


def test_dxf_split_filename_carries_drawing_number(project_dir):
    """A numbered project (page_template set) renders PNGs as "<number>
    <name>.png" -- the per-element split DXF must reuse that same stem
    (e.g. "202 Südfassade.dxf"), matching the Level label the FreeCAD macro
    assigns, instead of a bare element-name filename."""
    meta_path = project_dir / "sections" / "sections.json"
    meta = json.loads(meta_path.read_text())
    old_png = project_dir / "sections" / "nord.png"
    numbered_png = project_dir / "sections" / "202 Südfassade.png"
    old_png.rename(numbered_png)
    for img in meta["images"]:
        if img["name"] == "nord":
            img["filepath"] = str(numbered_png)
    meta_path.write_text(json.dumps(meta))

    layout = load_layout(meta_path)
    written, warnings = write_dxf_split(layout, project_dir / "sections")
    assert warnings == []
    names = {p.name for p in written}
    assert "202 Südfassade.dxf" in names
    assert "nord.dxf" not in names


def test_oversized_image_gets_tiled(project_dir, monkeypatch):
    # Shrink the shared budget (layout.py) so the tiny test PNG counts as
    # oversized -- dxf_export now delegates to layout.compute_image_tiles.
    # nord is 12x8 m real-world -> at 4x3 px each pixel covers ~3x2.67 m. The
    # tile grid is anchored to a lattice fixed in world space (see
    # compute_image_tiles' docstring), and nord's world position isn't
    # lattice-aligned, so it spans a 3x3 lattice -> 6 non-empty tiles at this
    # coarse a resolution (see test_freecad_macro.test_oversized_image_gets_tiled).
    monkeypatch.setattr(layout_mod, "_CAD_DECODE_BUDGET", 8)  # bytes

    class _Proj:
        tile_big_png = True

    layout = load_layout(project_dir / "sections" / "sections.json")
    dxf_path = project_dir / "Test_House.dxf"
    warnings = write_dxf(layout, dxf_path, proj=_Proj())
    assert any("nord" in w and "lossless" in w for w in warnings)
    tiles = sorted((project_dir / "sections").glob("nord_cadtile_r*_c*.png"))
    assert len(tiles) == 6
    doc = ezdxf.readfile(dxf_path)
    files = {i.image_def.dxf.filename for i in doc.modelspace().query("IMAGE")}
    assert all(any(t.name in f for f in files) for t in tiles)
    assert "sections/nord.png" not in files
    with Image.open(tiles[0]) as im:
        assert im.size[0] <= 2 and im.size[1] <= 2   # cropped, never resized


def test_oversized_image_tile_big_png_false_falls_back_to_downsample(project_dir, monkeypatch):
    # Same oversized-budget setup as test_oversized_image_gets_tiled, but with
    # tile_big_png=False -- must produce the old single-sidecar downsample
    # (_cadview.png) instead of a tile grid. This is the exact path feeding
    # QCAD/LibreCAD, the two CADs already validated against the tiled output.
    monkeypatch.setattr(layout_mod, "_CAD_DECODE_BUDGET", 8)  # bytes

    class _Proj:
        tile_big_png = False

    layout = load_layout(project_dir / "sections" / "sections.json")
    dxf_path = project_dir / "Test_House.dxf"
    warnings = write_dxf(layout, dxf_path, proj=_Proj())

    assert not any("lossless" in w for w in warnings)
    assert not list((project_dir / "sections").glob("nord_cadtile_r*_c*.png"))
    cadview = project_dir / "sections" / "nord_cadview.png"
    assert cadview.is_file()

    doc = ezdxf.readfile(dxf_path)
    files = {i.image_def.dxf.filename for i in doc.modelspace().query("IMAGE")}
    assert any("nord_cadview" in f for f in files)


def test_cli_export_dxf(project_dir):
    toml = project_dir / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (project_dir / "fake.laz").touch()
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "dxf", str(toml)])
    assert res.exit_code == 0, res.output
    assert (project_dir / "Test_House.dxf").is_file()
    assert "DXF sheet →" in res.output
    assert (project_dir / "sections" / "nord.dxf").is_file()
    assert "4 per-element DXF(s)" in res.output

    res = runner.invoke(cli_main, ["export", "dxf", "--no-split", str(toml)])
    assert res.exit_code == 0, res.output
    assert "per-element" not in res.output


def test_cli_export_macro(project_dir):
    toml = project_dir / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (project_dir / "fake.laz").touch()
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "macro", str(toml)])
    assert res.exit_code == 0, res.output
    assert (project_dir / "Test_House.FCMacro").is_file()


def test_cli_export_images(project_dir):
    toml = project_dir / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (project_dir / "fake.laz").touch()
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "images", str(toml)])
    assert res.exit_code == 0, res.output
    out_dir = project_dir / "Test_House_images"
    assert out_dir.is_dir()
    assert {p.name for p in out_dir.glob("*.png")} == {
        "nord.png", "AA.png", "EG.png", "1. OG.png"
    }
    assert "4 image(s)" in res.output
    # The originals are untouched -- this is a copy, not a move.
    assert (project_dir / "sections" / "nord.png").is_file()


def test_cli_export_images_warns_on_missing_png(project_dir):
    (project_dir / "sections" / "nord.png").unlink()
    toml = project_dir / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (project_dir / "fake.laz").touch()
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "images", str(toml)])
    assert res.exit_code == 0, res.output
    assert "nord" in res.output and "not found" in res.output
    assert "3 image(s)" in res.output


def test_cli_export_without_sections_json(tmp_path):
    toml = tmp_path / "Empty.toml"
    toml.write_text(
        '[project]\nname = "Empty"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (tmp_path / "fake.laz").touch()
    runner = CliRunner()
    res = runner.invoke(cli_main, ["export", "dxf", str(toml)])
    assert res.exit_code != 0
    assert "sections.json" in res.output
    assert "cloud2section run" in res.output


# ── LV95 origin / Z0 altitude annotations ────────────────────────────────────

def _geo_proj(**overrides):
    from types import SimpleNamespace
    defaults = dict(origin_e=2753295.017, origin_n=1179893.654,
                    origin_elevation=600.0, scale="1:100")
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_dxf_georef_annotations(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    dxf_path = project_dir / "geo.dxf"
    write_dxf(layout, dxf_path, proj=_geo_proj())
    msp = ezdxf.readfile(dxf_path).modelspace()
    mtexts = list(msp.query("MTEXT"))
    # one origin text per plan (2) + one Z0 altitude text
    assert len(mtexts) == 3
    origin = [m for m in mtexts if m.dxf.layer in ("EG", "1. OG")]
    assert len(origin) == 2
    for m in origin:
        assert "E 2'753'295.02" in m.text
        assert "N 1'179'893.65" in m.text
        assert "600 m ü. M." in m.text
        assert m.dxf.char_height == 175.0          # 1.75 mm print em at 1:100
    z0 = [m for m in mtexts if m.dxf.layer == "Z0"]
    assert len(z0) == 1
    assert z0[0].text == "+/- 0.00 = 600 m ü. M."


def test_dxf_no_georef_no_mtext(project_dir):
    dxf_path, _ = _write(project_dir)               # proj=None
    assert len(ezdxf.readfile(dxf_path).modelspace().query("MTEXT")) == 0


def test_dxf_split_georef_annotations(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    write_dxf_split(layout, project_dir / "sections", proj=_geo_proj())
    # vertical: altitude text above the local Z0 line, no origin text
    msp = ezdxf.readfile(project_dir / "sections" / "nord.dxf").modelspace()
    mtexts = list(msp.query("MTEXT"))
    assert len(mtexts) == 1
    assert mtexts[0].text == "+/- 0.00 = 600 m ü. M."
    assert mtexts[0].dxf.layer == "Z0"
    # plan: origin text near the real-world origin, no Z0 text
    msp = ezdxf.readfile(project_dir / "sections" / "EG.dxf").modelspace()
    mtexts = list(msp.query("MTEXT"))
    assert len(mtexts) == 1
    assert "E 2'753'295.02" in mtexts[0].text
    x, y = mtexts[0].dxf.insert.x, mtexts[0].dxf.insert.y
    assert abs(x - 400.0) < 1e-6 and abs(y - 425.0) < 1e-6   # offset + text_h


def test_dxf_partial_georef_only_elevation(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    dxf_path = project_dir / "geo_part.dxf"
    write_dxf(layout, dxf_path,
              proj=_geo_proj(origin_e=None, origin_n=None))
    msp = ezdxf.readfile(dxf_path).modelspace()
    mtexts = list(msp.query("MTEXT"))
    assert len(mtexts) == 3
    for m in mtexts:
        assert "E " not in m.text and "N " not in m.text
