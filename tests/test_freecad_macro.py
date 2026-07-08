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
from cloud2section.freecad_macro import generate_macro, render_macro, _split_postal_city
from cloud2section.layout import load_layout

DATA = Path(__file__).parent / "data"


def _elem(name: str, include_layout: bool = True) -> SimpleNamespace:
    """Minimal stand-in for a SectionDef/PlanDef -- render_macro's numbering
    path only reads .name and .include_layout."""
    return SimpleNamespace(name=name, include_layout=include_layout)


def _fake_proj(**overrides) -> SimpleNamespace:
    """Minimal stand-in for project.Project exposing only the attributes
    render_macro's page-template path actually reads. facades/sections/plans
    default to one entry per element in the shared layout fixture (facade
    "nord", section "AA", plans "EG"/"1. OG"), each include_layout=True, so
    every element gets a page/number by default -- override to test gating."""
    defaults = dict(
        name="Test House", page_template=None, project_code="",
        project_title="", building_name="",
        project_street="", project_town="",
        owner_name="", owner_address1="", owner_address2="",
        plan_type="Gebäudeaufnahme", drawn_by="", drawn_date="",
        scale="1:100",
        facades=[_elem("nord")],
        sections=[_elem("AA")],
        plans=[_elem("EG"), _elem("1. OG")],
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
    assert "def _upsert_page(" in text          # header helper, always defined
    assert "def _upsert_datum_pair(" in text    # header helper, always defined
    assert "def _upsert_draft_view(" in text    # header helper, always defined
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
        page_template="/abs/path/template.svg", project_code="MYH",
        project_title="Test House Title", building_name="Test Building",
        project_street="Bahnhofstrasse 1", project_town="8000 Zürich",
        owner_name="Jane Doe", owner_address1="Seestrasse 2",
        owner_address2="8001 Zürich",
        plan_type="Vorstudien", drawn_by="LC", drawn_date="07/07/2026",
    )
    text = render_macro(layout, proj=proj)

    # A To-print group (inside the Level) + a page + a live print view per
    # element. The page (and only the page) is filed into the shared "Layout"
    # group, not the Level. No more tracing-guide rectangle (removed).
    assert "_toprint = _upsert_group('nordToPrint', 'nord To print')" in text
    assert "_nest(_level, _toprint)" in text
    assert "_nest(_layout, _page)" in text
    assert "_nest(_level, _page)" not in text
    # Source is a single App::PropertyLink on TechDraw::DrawViewDraft, not a
    # list -- passing [_toprint] here previously raised a silently-swallowed
    # TypeError that also skipped Scale and page.addView() (see freecad_macro
    # docstring). Scale comes from proj.scale ("1:100" default -> 1/100 = 0.01).
    assert "_upsert_draft_view('nordDraftView', _page, _toprint, 0.01)" in text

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
    assert "'Scale': '1:100'" in text   # from proj.scale (SCALE_OPTIONS[0] default)

    # No tracing-guide rectangle any more (removed in v0.15.0, superseded by
    # the DraftView).
    assert "Trace bbox" not in text
    assert "_upsert_rect(" not in text

    # Composite drawing-number field: "ProjectCode PlanNumber PlanName A3 Scale",
    # with ":" replaced by "-" (PDF filenames shouldn't contain ":", and this
    # string doubles as the Page's Label -- see below).
    # nord is the only facade (include_layout=True by default) -> 200.
    assert "'PlanNr': 'MYH 200 nord A3 1-100'" in text
    # AA is the only section -> 300.
    assert "'PlanNr': 'MYH 300 AA A3 1-100'" in text
    # The Page's own Label is set to the same composite string (drives
    # FreeCAD's suggested PDF export filename).
    assert "_upsert_page('nordPage', 'MYH 200 nord A3 1-100', '/abs/path/template.svg'" in text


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
    assert "_upsert_page('nordPage', 'MYH" not in text  # no project_code here -> blank
    assert "_upsert_page('nordPage', '200 nord A3 1-100', '/abs/path/template.svg', {" in text


# ── include_layout gating & plan numbering ───────────────────────────────────

def test_excluded_element_gets_no_page_or_number(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord", include_layout=False)],
    )
    text = render_macro(layout, proj=proj)
    assert "nordPage" not in text
    assert "nordToPrint" not in text
    assert "nordDraftView" not in text
    # Level label stays unnumbered for the excluded element...
    assert "_upsert_level('nord', 'nord', 'nord'," in text
    # ...but the included section still gets its page and a number.
    assert "'PlanNr': 'MYH 300 AA A3" not in text  # project_code blank here
    assert "AAPage" in text


def test_numbering_bases_per_kind_and_order(project_dir):
    """Plans start at 100 (in list order), facades at 200, sections at 300."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "_upsert_level('EG', '100 EG', 'EG'," in text
    assert "_upsert_level('1OG', '101 1. OG', '1. OG'," in text
    assert "_upsert_level('nord', '200 nord', 'nord'," in text
    assert "_upsert_level('AA', '300 AA', 'AA'," in text


def test_reordering_plans_updates_numbers(project_dir):
    """Numbers are recomputed fresh from list order every call -- swapping
    two plans' order in `proj.plans` swaps their numbers on the next render,
    with no persisted state to go stale."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        plans=[_elem("1. OG"), _elem("EG")],   # reversed
    )
    text = render_macro(layout, proj=proj)
    assert "_upsert_level('1OG', '100 1. OG', '1. OG'," in text
    assert "_upsert_level('EG', '101 EG', 'EG'," in text


def test_only_included_elements_consume_a_number(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        plans=[_elem("EG", include_layout=False), _elem("1. OG")],
    )
    text = render_macro(layout, proj=proj)
    # EG is excluded and consumes no number; "1. OG" still gets the base (100).
    assert "_upsert_level('EG', 'EG', 'EG'," in text
    assert "_upsert_level('1OG', '100 1. OG', '1. OG'," in text


# ── merged datum object ──────────────────────────────────────────────────────

def test_datums_merged_into_one_object_per_element(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert "def _upsert_datum_pair(" in text
    assert "def _upsert_datum(" not in text
    assert text.count("_upsert_datum_pair(") == 1 + 4  # def + one call per element
    assert "_upsert_datum_pair('nordDatum', 'nord Datum'," in text
    assert "'nordDatumA'" not in text
    assert "'nordDatumB'" not in text


# ── C2SKey idempotent lookup (migration fallback) ────────────────────────────
# Full behavioral verification (adopt-in-place vs duplicate) needs a live
# FreeCAD session -- see CLAUDE.md/the plan's Verification section. These are
# static checks that the generated source actually threads the legacy label
# through as a migration fallback argument.

def test_level_and_building_calls_carry_legacy_label_fallback(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg", project_code="MYH")
    text = render_macro(layout, proj=proj)
    assert "def _find_by_key(key):" in text
    assert "def _find_by_label(label):" in text
    # Level: key=base ('nord'), display label ('200 nord'), legacy label ('nord').
    assert "_upsert_level('nord', '200 nord', 'nord'," in text
    # Building: display label (project code 'MYH'), legacy label (layout.project).
    assert "_upsert_building('MYH', 'Test House'," in text


# ── Pages live in a single "Layout" group, not inside each Level (v0.15.1) ──

def test_pages_grouped_under_layout_not_levels(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "_layout = _upsert_group('Layout', 'Layout')" in text
    # Every page goes into _layout, none into a Level.
    assert text.count("_nest(_layout, _page)") == 4   # one per element
    assert "_nest(_level, _page)" not in text
    # "To print" groups still live inside their Level (unaffected).
    assert "_nest(_level, _toprint)" in text
    # Layout is filed under the Building only once, after the Z0 line, so it
    # sits at the bottom of Building's children in the tree.
    z0_idx = text.index("_nest(_building, _z0)")
    layout_nest_idx = text.index("_nest(_building, _layout)")
    assert layout_nest_idx > z0_idx


def test_no_layout_group_when_no_page_template(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)   # proj=None
    assert "_upsert_group('Layout', 'Layout')" not in text
    assert "_nest(_building, _layout)" not in text


# ── Scale dropdown drives both the title block and the DraftView (v0.15.1) ──

def test_scale_1_50_option(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg", scale="1:50")
    text = render_macro(layout, proj=proj)
    assert "'Scale': '1:50'" in text
    assert "_upsert_draft_view('nordDraftView', _page, _toprint, 0.02)" in text  # 1/50


def test_draft_view_x_offset_left_of_centre(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "view.X = -30.0" in text


# ── Site gets the project address via its native fields (v0.15.1) ───────────
# Verified against a real generated .FCStd's Document.xml: Arch::Site already
# has Address/PostalCode/City/Country properties -- these are used directly
# instead of inventing custom cloud2section-prefixed ones.

def test_split_postal_city():
    assert _split_postal_city("8000 Zürich") == ("8000", "Zürich")
    assert _split_postal_city("1000 Lausanne 1") == ("1000", "Lausanne 1")
    assert _split_postal_city("Zürich") == ("", "Zürich")
    assert _split_postal_city("") == ("", "")
    assert _split_postal_city("  8000   Zürich  ") == ("8000", "Zürich")
    # No digit in the leading token -> not a postal code, don't split.
    assert _split_postal_city("Beta town") == ("", "Beta town")


def test_site_populated_with_native_address_properties(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        project_street="Bahnhofstrasse 1", project_town="8000 Zürich",
    )
    text = render_macro(layout, proj=proj)
    assert (
        "_upsert_site('Site', {'Address': 'Bahnhofstrasse 1', "
        "'PostalCode': '8000', 'City': 'Zürich'})"
    ) in text


def test_building_no_longer_carries_custom_address_properties(project_dir):
    """ProjectStreet/ProjectTown used to be custom Building properties;
    that data now lives on Site's native Address/PostalCode/City instead, so
    Building's info dict must not duplicate it. (editable_texts, a separate
    dict for the SVG title block, legitimately still has these keys -- so
    this must check the `_upsert_building(...)` call line specifically, not
    the whole macro text.)"""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        project_street="Bahnhofstrasse 1", project_town="8000 Zürich",
    )
    text = render_macro(layout, proj=proj)
    building_line = next(l for l in text.splitlines() if l.startswith("_building = "))
    assert "ProjectStreet" not in building_line
    assert "ProjectTown" not in building_line
    assert "ProjectCode" in building_line   # still a custom Building property
