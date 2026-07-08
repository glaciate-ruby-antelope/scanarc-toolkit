"""FreeCAD macro export: oversized-image decode-budget sidecar (mirrors the
DXF `_dxfview.png` protection in tests/test_dxf.py, same root cause -- Qt's
~128 MB decoded-image allocation ceiling, which FreeCAD's own Image workbench
shares)."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import cloud2section.freecad_macro as freecad_macro
from cloud2section.freecad_macro import generate_macro, render_macro, _suggest_scale
from cloud2section.layout import load_layout

DATA = Path(__file__).parent / "data"


def _fake_proj(**overrides) -> SimpleNamespace:
    """Minimal stand-in for project.Project exposing only the attributes
    render_macro's page-template path actually reads."""
    defaults = dict(
        name="Test House", page_template=None,
        project_title="", building_name="",
        project_street="", project_town="",
        owner_name="", owner_address1="", owner_address2="",
        plan_type="Gebäudeaufnahme", drawn_by="", drawn_date="",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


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


# ── Print pages (TechDraw, v0.14.0) ──────────────────────────────────────────

def test_no_proj_emits_no_page_objects(project_dir):
    """render_macro(layout) / proj=None -- the header always defines the new
    helpers, but nothing per-element should be emitted or invoked."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert "def _upsert_page(" in text      # header helper, always defined
    assert "def _upsert_rect(" in text      # header helper, always defined
    assert "_page = _upsert_page(" not in text     # per-element call site
    assert "_toprint = _upsert_group(" not in text  # per-element call site
    assert "ToPrint" not in text


def test_proj_without_page_template_emits_no_page_objects(project_dir):
    """A Project with every address field set but page_template=None must
    still be a full no-op for the page-generation path."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(owner_name="Jane Doe")
    text = render_macro(layout, proj=proj)
    assert "ToPrint" not in text
    assert "_page = _upsert_page(" not in text


def test_proj_with_page_template_emits_page_and_toprint_group(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        project_title="Test House Title", building_name="Test Building",
        project_street="Bahnhofstrasse 1", project_town="8000 Zürich",
        owner_name="Jane Doe", owner_address1="Seestrasse 2",
        owner_address2="8001 Zürich",
        plan_type="Vorstudien", drawn_by="LC", drawn_date="07/07/2026",
    )
    text = render_macro(layout, proj=proj)

    # One To-print group + page per element, correctly nested under its Level.
    assert "_toprint = _upsert_group('nordToPrint', 'nord To print')" in text
    assert "_nest(_level, _toprint)" in text
    assert "if _level_created:" in text
    assert "_upsert_rect('nordBbox', 'nord Trace bbox'" in text
    assert "_nest(_toprint, doc.getObject('nordBbox'))" in text
    assert "_nest(_level, _page)" in text

    # Editable-text values threaded through correctly for one element.
    # ProjectName/BuildingName come from the dedicated project_title/
    # building_name fields, decoupled from proj.name (v0.14.1).
    assert "'ProjectName': 'Test House Title'" in text
    assert "'BuildingName': 'Test Building'" in text
    assert "'ProjectStreet': 'Bahnhofstrasse 1'" in text
    assert "'ProjectTown': '8000 Zürich'" in text
    assert "'OwnerName': 'Jane Doe'" in text
    assert "'OwnerAddress1': 'Seestrasse 2'" in text
    assert "'OwnerAddress2': '8001 Zürich'" in text
    assert "'PlanName': 'nord'" in text   # per-element name, not shared
    assert "'PlanName': 'AA'" in text
    assert "'PlanType': 'Vorstudien'" in text
    assert "'DrawnInfo': 'Gezeichnet von LC 07/07/2026'" in text
    assert "template.svg" in text


def test_drawn_info_strips_when_drawn_by_and_date_blank(project_dir):
    """Blank drawn_by/drawn_date shouldn't leave a dangling trailing space."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "'DrawnInfo': 'Gezeichnet von'" in text


def test_page_template_path_passed_through_literally(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "_upsert_page('nordPage', 'nord Page', '/abs/path/template.svg', {" in text


# ── _suggest_scale ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("width_mm,height_mm,expected", [
    (1000, 800, "1 : 10"),          # tiny element -> smallest scale that fits
    (3500, 2500, "1 : 10"),         # exactly the usable area at 1:10
    (7000, 5000, "1 : 20"),
    (17500, 12500, "1 : 50"),
    (35000, 25000, "1 : 100"),
    (350000, 250000, "1 : 1000"),   # huge -> largest available ratio
    (3_500_000, 2_500_000, "1 : 1000"),  # bigger than any ratio can fit -> fallback
])
def test_suggest_scale(width_mm, height_mm, expected):
    assert _suggest_scale(width_mm, height_mm) == expected
