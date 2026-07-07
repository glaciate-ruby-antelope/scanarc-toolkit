"""FreeCAD macro export: oversized-image decode-budget sidecar (mirrors the
DXF `_dxfview.png` protection in tests/test_dxf.py, same root cause -- Qt's
~128 MB decoded-image allocation ceiling, which FreeCAD's own Image workbench
shares)."""

import json
from pathlib import Path

import pytest
from PIL import Image

import cloud2section.freecad_macro as freecad_macro
from cloud2section.freecad_macro import generate_macro, render_macro
from cloud2section.layout import load_layout

DATA = Path(__file__).parent / "data"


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


def test_image_within_budget_is_referenced_unchanged(project_dir):
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out)
    assert warnings == []
    text = out.read_text(encoding="utf-8")
    assert "nord.png" in text
    assert "_fcview" not in text


def test_oversized_image_gets_fcview_sidecar(project_dir, monkeypatch):
    # Shrink the budget so the tiny 4x3 test PNG counts as oversized.
    monkeypatch.setattr(freecad_macro, "_CAD_DECODE_BUDGET", 8)  # bytes
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out)
    assert any("_fcview" in w for w in warnings)

    sidecar = project_dir / "sections" / "nord_fcview.png"
    assert sidecar.is_file()
    with Image.open(sidecar) as im:
        assert im.size[0] < 4                      # downscaled from 4x3

    text = out.read_text(encoding="utf-8")
    assert "nord_fcview.png" in text
    assert repr(str(project_dir / "sections" / "nord.png")) not in text

    # The full-resolution original is untouched.
    with Image.open(project_dir / "sections" / "nord.png") as im:
        assert im.size == (4, 3)


def test_sidecar_reused_when_fresh(project_dir, monkeypatch):
    monkeypatch.setattr(freecad_macro, "_CAD_DECODE_BUDGET", 8)
    out = project_dir / "out.FCMacro"
    generate_macro(project_dir / "sections" / "sections.json", out)
    sidecar = project_dir / "sections" / "nord_fcview.png"
    mtime_1 = sidecar.stat().st_mtime

    generate_macro(project_dir / "sections" / "sections.json", out)
    assert sidecar.stat().st_mtime == mtime_1        # not rewritten, still fresh


def test_missing_image_file_is_left_unchanged(project_dir, monkeypatch):
    """A missing/unreadable PNG isn't a sidecar candidate -- _upsert_plane
    already reports that case at macro-execution time; nothing should change
    here (no crash, no spurious warning, original path preserved) even though
    the (tiny) decode budget makes every other image in the fixture oversized."""
    monkeypatch.setattr(freecad_macro, "_CAD_DECODE_BUDGET", 8)
    (project_dir / "sections" / "nord.png").unlink()
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out)
    assert not any("nord" in w for w in warnings)
    assert not (project_dir / "sections" / "nord_fcview.png").is_file()
    text = out.read_text(encoding="utf-8")
    assert "nord.png" in text
    assert "nord_fcview" not in text


def test_render_macro_warnings_param_is_optional(project_dir):
    """render_macro() must still work when called without a warnings list
    (e.g. any external caller that predates this feature)."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert "nord.png" in text
