"""FreeCAD macro export: oversized-image tiling, gated on TWO budgets (an
image trips either one). The byte budget parallels the DXF tiling in
tests/test_dxf.py (both hit a decoded-byte ceiling, and both now go through
the same shared `layout.compute_image_tiles`/`<stem>_cadtile_rX_cY.png`
lossless crops). The pixel budget is FreeCAD-specific: `Image::ImagePlane` is
GPU-textured and hits a pixel-*area* ceiling the byte budget alone can't
catch for greyscale images (see `_CAD_TEXTURE_PIXEL_BUDGET`'s docstring in
layout.py) -- applied to both consumers now."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import cloud2section.freecad_macro as freecad_macro
import cloud2section.layout as layout_mod
from cloud2section.freecad_macro import (
    generate_macro, render_macro, _split_postal_city, _section_letter,
    _decoded_bytes,
)
from cloud2section.layout import compute_layout, load_layout

DATA = Path(__file__).parent / "data"


def test_decoded_bytes_by_mode():
    # LA (transparent xray) is 2 bytes/px, distinct from L's 1 and RGB/RGBA's 4.
    assert _decoded_bytes((10, 10), "L") == 100
    assert _decoded_bytes((10, 10), "LA") == 200
    assert _decoded_bytes((10, 10), "RGB") == 400
    assert _decoded_bytes((10, 10), "RGBA") == 400


def _elem(name: str, include_layout: bool = True, drawing_number=None,
          building: str = "") -> SimpleNamespace:
    """Minimal stand-in for a SectionDef/PlanDef -- render_macro's numbering
    path only reads .name, .include_layout, .drawing_number and .building."""
    return SimpleNamespace(name=name, include_layout=include_layout,
                            drawing_number=drawing_number, building=building)


def _fake_proj(**overrides) -> SimpleNamespace:
    """Minimal stand-in for project.Project exposing only the attributes
    render_macro's page-template path actually reads. facades/sections/plans
    default to one entry per element in the shared layout fixture (facade
    "nord", section "AA", plans "EG"/"1. OG"), each include_layout=True, so
    every element gets a page/number by default -- override to test gating."""
    defaults = dict(
        name="Test House", page_template=None, project_code="",
        project_title="",
        project_street="", project_town="",
        owner_name="", owner_address1="", owner_address2="", owner_label="Bauherr",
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
    assert "_cadtile" not in text
    # Untiled case: a single-entry tiles list named exactly the image's own
    # name -- no "Tiles" group wrapper, same object FreeCAD ends up with as
    # before tiling existed.
    assert "_upsert_image_tiles('nordImage', 'nord Image', [('nordImage'," in text


def test_oversized_image_gets_tiled(project_dir, monkeypatch):
    # Shrink the shared pixel budget (layout.py) so the tiny 4x3 test PNG
    # counts as oversized -- freecad_macro now delegates to
    # layout.compute_image_tiles, so the budget constants monkeypatched must
    # live on that module. nord is 12x8 m real-world -> at 4x3 px each pixel
    # covers ~3x2.67 m. The tile grid is anchored to a lattice fixed in WORLD
    # space (not nord's own corner, see compute_image_tiles' docstring), and
    # nord's world position (120..12120, 18760..26760 mm) isn't lattice-
    # aligned, so it spans 3x3 = 9 lattice cells; the bottom row rounds to 0
    # px at this coarse a resolution and is dropped, leaving 6 real tiles.
    monkeypatch.setattr(layout_mod, "_CAD_TEXTURE_PIXEL_BUDGET", 8)  # px
    out = project_dir / "out.FCMacro"
    proj = _fake_proj(tile_big_png=True)
    warnings = generate_macro(project_dir / "sections" / "sections.json", out, proj=proj)
    assert any("nord" in w and "lossless" in w for w in warnings)

    tiles = sorted((project_dir / "sections").glob("nord_cadtile_r*_c*.png"))
    assert len(tiles) == 6
    for t in tiles:
        with Image.open(t) as im:
            assert im.size[0] <= 2 and im.size[1] <= 2   # cropped, never resized

    text = out.read_text(encoding="utf-8")
    # The generated call passes the whole tiles list to the runtime helper --
    # the group name ("nordImageTiles") is only constructed inside that
    # helper at macro-execution time, so it isn't a literal string here.
    assert "_upsert_image_tiles('nordImage', 'nord Image', [" in text
    assert "'nordImageR4C0'" in text                # one tile's own name
    assert repr(str(project_dir / "sections" / "nord.png")) not in text

    # The full-resolution original is untouched.
    with Image.open(project_dir / "sections" / "nord.png") as im:
        assert im.size == (4, 3)


def test_oversized_by_bytes_alone_gets_tiled(project_dir, monkeypatch):
    """A big RGB image can trip the byte budget while staying well under the
    pixel budget (this is real: 200x200 px RGB is only 40000 px but 160000
    decoded bytes) -- the two checks are additive, not either/or."""
    monkeypatch.setattr(layout_mod, "_CAD_DECODE_BUDGET", 8)  # bytes
    out = project_dir / "out.FCMacro"
    proj = _fake_proj(tile_big_png=True)
    warnings = generate_macro(project_dir / "sections" / "sections.json", out, proj=proj)
    assert any("nord" in w and "lossless" in w for w in warnings)
    assert (project_dir / "sections" / "nord_cadtile_r4_c0.png").is_file()


def test_sidecar_reused_when_fresh(project_dir, monkeypatch):
    monkeypatch.setattr(layout_mod, "_CAD_TEXTURE_PIXEL_BUDGET", 8)
    out = project_dir / "out.FCMacro"
    proj = _fake_proj(tile_big_png=True)
    generate_macro(project_dir / "sections" / "sections.json", out, proj=proj)
    sidecar = project_dir / "sections" / "nord_cadtile_r4_c0.png"
    mtime_1 = sidecar.stat().st_mtime

    generate_macro(project_dir / "sections" / "sections.json", out, proj=proj)
    assert sidecar.stat().st_mtime == mtime_1        # not rewritten, still fresh


def test_missing_image_file_is_left_unchanged(project_dir, monkeypatch):
    """A missing/unreadable PNG isn't a tiling candidate -- _upsert_plane
    already reports that case at macro-execution time; nothing should change
    here (no crash, no spurious warning, original path preserved) even though
    the (tiny) decode budget makes every other image in the fixture oversized."""
    monkeypatch.setattr(layout_mod, "_CAD_TEXTURE_PIXEL_BUDGET", 8)
    (project_dir / "sections" / "nord.png").unlink()
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out)
    assert not any("nord" in w for w in warnings)
    assert not (project_dir / "sections" / "nord_cadtile_r4_c0.png").is_file()
    text = out.read_text(encoding="utf-8")
    assert "nord.png" in text
    assert "nord_cadtile" not in text


def test_proj_tile_big_png_false_falls_back_to_downsample(project_dir, monkeypatch):
    """proj.tile_big_png=False (Project settings > Settings > "Tile big PNG"
    unchecked) restores the old single-sidecar downsample for an oversized
    element instead of the tile grid."""
    monkeypatch.setattr(layout_mod, "_CAD_TEXTURE_PIXEL_BUDGET", 8)  # px
    out = project_dir / "out.FCMacro"
    proj = _fake_proj(tile_big_png=False)
    warnings = generate_macro(project_dir / "sections" / "sections.json", out, proj=proj)
    assert any("nord" in w and "downsampled copy" in w for w in warnings)
    assert (project_dir / "sections" / "nord_cadview.png").is_file()
    assert not list((project_dir / "sections").glob("nord_cadtile_*"))
    text = out.read_text(encoding="utf-8")
    assert "_upsert_image_tiles('nordImage', 'nord Image', [('nordImage'," in text


def test_tile_grid_shrinks_are_idempotent_in_helper_source(project_dir):
    """The runtime helper this feature adds (_upsert_image_tiles) must clean
    up a leftover tile group when a re-run's tiles list goes back to a single
    (untiled) entry, and vice versa -- verified structurally here (no live
    FreeCAD session in this test suite); see CLAUDE.md's Verification section
    for the headless double-run check."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert "def _upsert_image_tiles(base_name, base_label, tiles):" in text
    assert "def _expected_names(tiles):" in text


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
        project_title="Test House Title",
        project_street="Bahnhofstrasse 1", project_town="8000 Zürich",
        owner_name="Jane Doe", owner_address1="Seestrasse 2",
        owner_address2="8001 Zürich",
        plan_type="Vorstudien", drawn_by="LC", drawn_date="07/07/2026",
        facades=[_elem("nord", building="Haus A")],
    )
    text = render_macro(layout, proj=proj)

    # A To-print group (inside the Level) + a page + a live print view per
    # element. The page (and only the page) is filed into the shared "Layout"
    # group, not the Level. No more tracing-guide rectangle (removed).
    # "200" is nord's drawing number (facades start at 200) -- the To-print
    # group's label is just "<number> to print" (v0.28.0 -- no element name,
    # unlike the Level label, which still carries it).
    assert "_toprint = _upsert_group('nordToPrint', '200 to print')" in text
    assert "_nest(_level, _toprint)" in text
    assert "_nest(_layout, _page)" in text
    assert "_nest(_level, _page)" not in text
    # Source is a single App::PropertyLink on TechDraw::DrawViewDraft, not a
    # list -- passing [_toprint] here previously raised a silently-swallowed
    # TypeError that also skipped Scale and page.addView() (see freecad_macro
    # docstring). Scale comes from proj.scale ("1:100" default -> 1/100 = 0.01).
    assert "_upsert_draft_view('nordDraftView', _page, _toprint, 0.01, 0.05)" in text

    # Editable-text values threaded through correctly for one element.
    # ProjectName comes from the dedicated project_title field, decoupled
    # from proj.name (v0.14.1). BuildingName is per element (v0.64.0): the
    # element's own `building`, blank when unset. The Arch Building object's
    # own BuildingName is always blank (no project-level building, v0.67.2).
    assert "'ProjectName': 'Test House Title'" in text
    assert "'BuildingName': 'Haus A'" in text
    building_line = next(l for l in text.splitlines() if l.startswith("_building = _upsert_building("))
    assert "'BuildingName': ''" in building_line
    assert "'BuildingName': ''" in text   # the other elements: no building set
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


def test_paper_size_a1_changes_plan_nr_and_draft_view_placement(project_dir):
    """paper_size="A1" (default falls back to "A3" via getattr) must change
    BOTH the PlanNr title-block text's paper-size segment AND the fresh "To
    print" DraftView's X/Y centring -- see
    freecad_macro._DRAFT_VIEW_XY_BY_PAPER_SIZE."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg", project_code="MYH",
                       paper_size="A1")
    text = render_macro(layout, proj=proj)

    assert "'PlanNr': 'MYH 200 nord A1 1-100'" in text
    assert "view.X = 390.5" in text
    assert "view.Y = 297.0" in text
    assert "view.X = 180.0" not in text
    assert "view.Y = 150.0" not in text


def test_paper_size_defaults_to_a3_draft_view_placement(project_dir):
    """A fake proj with no paper_size attribute at all (getattr fallback)
    must still emit the historical A3 constants unchanged."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg", project_code="MYH")
    text = render_macro(layout, proj=proj)

    assert "'PlanNr': 'MYH 200 nord A3 1-100'" in text
    assert "view.X = 180.0" in text
    assert "view.Y = 150.0" in text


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
    assert "_upsert_draft_view('nordDraftView', _page, _toprint, 0.02, 0.1)" in text  # 1/50


def test_letter_tag_uses_annotation_scale_convention(project_dir):
    """Draft::Text letter tags follow the BIM annotation-scale convention:
    FontSize = the 3.5 mm (10 pt) print em, ViewObject.ScaleMultiplier = the
    proj.scale denominator (displayed 3D size = FontSize x ScaleMultiplier).
    The multiplier MUST be baked into the emitted macro: Draft.make_text seeds
    it from the importing session's own DefaultAnnoScaleMultiplier preference,
    so an earlier version that baked the full 350 mm display height into
    FontSize and left the multiplier implicit rendered tags 100x too big
    (35 m) in any session whose annotation scale was already 1:100 (real
    report: "text labels are huge after macro import")."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "def _upsert_text(key, label, text, x, y, z, tag_h=3.5, tag_mult=100):" in text
    assert "obj.ViewObject.ScaleMultiplier = tag_mult" in text

    proj_50 = _fake_proj(page_template="/abs/path/template.svg", scale="1:50")
    assert "tag_h=3.5, tag_mult=50):" in render_macro(layout, proj=proj_50)

    # proj=None (no pages, tags never emitted) keeps the 1:100 default inert.
    assert "tag_h=3.5, tag_mult=100):" in render_macro(layout)


def test_draft_view_position_page_centre_minus_title_block(project_dir):
    """X/Y are absolute page coordinates (bottom-left origin, A3 landscape =
    420x297 mm) -- X=180 is page-centre (210) minus 3 cm for the title
    block; Y=150 is (rounded) page-centre vertically."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    text = render_macro(layout, proj=proj)
    assert "view.X = 180.0" in text
    assert "view.Y = 150.0" in text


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


# ── Section-line markers on floor plans ─────────────────────────────────────
# A 1 m tick at each end of every facade/section's real-world P1->P2 pick,
# added to a plan's "To print" content -- letter-tagged when the element's
# name ends "... A - A"-style, tick-only (no tag) otherwise.

def test_section_letter_extraction():
    assert _section_letter("Schnitt A - A") == "A"
    assert _section_letter("B - B") == "B"
    assert _section_letter("querschnitt C-C") == "C"          # no spaces ok
    assert _section_letter("nord") is None                    # facade, no letter
    assert _section_letter("AA") is None                      # doubled, no dash
    assert _section_letter("Schnitt A - B") is None            # mismatched letters


def _section_marker_meta() -> dict:
    """Same shape as tests/data/layout_fixture.json, but the section is named
    "Schnitt A - A" (letter-taggable) alongside a facade "nord" that isn't."""
    return {
        "project": "Test House",
        "images": [
            {
                "type": "plan", "name": "EG",
                "filepath": "/nonexistent/proj/sections/EG.png",
                "center_mm": [1000.0, 2000.0, 1500.0],
                "xsize_mm": 8000.0, "ysize_mm": 6000.0, "alpha_deg": 0.0,
                "cell_size": 0.005, "render_mode": "xray",
                "z_bottom": 0.0, "z_top": 3.0,
                "u_min_m": -3.0, "u_max_m": 5.0, "v_min_m": -1.0, "v_max_m": 5.0,
            },
            {
                "type": "section", "name": "Schnitt A - A",
                "filepath": "/nonexistent/proj/sections/AA.png",
                "center_mm": [2000.0, 4000.0, 3000.0],
                "xsize_mm": 11300.0, "ysize_mm": 6400.0, "alpha_deg": 90.0,
                "cell_size": 0.005, "w_min_m": -2.0, "w_max_m": 0.0,
                "render_mode": "xray",
                "u_min_m": -0.8, "u_max_m": 10.5, "v_min_m": -0.2, "v_max_m": 6.2,
                "p1_xy": [2.0, -1.0], "p2_xy": [2.0, 9.0],
            },
            {
                "type": "facade", "name": "nord",
                "filepath": "/nonexistent/proj/sections/nord.png",
                "center_mm": [5000.0, 0.0, 3500.0],
                "xsize_mm": 12000.0, "ysize_mm": 8000.0, "alpha_deg": 0.0,
                "cell_size": 0.005, "w_min_m": -20.0, "w_max_m": 1.0,
                "render_mode": "surface",
                "u_min_m": -1.0, "u_max_m": 11.0, "v_min_m": -0.5, "v_max_m": 7.5,
                "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0],
            },
        ],
    }


def test_plan_gets_tick_marks_for_sections_only():
    layout = compute_layout(_section_marker_meta())
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")], plans=[_elem("EG")],
    )
    text = render_macro(layout, proj=proj)
    # Real-world P1 of "Schnitt A - A" is (2.0, -1.0) m == (2000.0, -1000.0) mm.
    assert (
        "_nest(_toprint, _upsert_line('EGSchnittAATickP1', "
        "'Schnitt A - A Section Tick P1', 2000.000, -1000.000, "
    ) in text
    assert "'EGSchnittAATickP2'" in text
    # Facades are excluded entirely -- no tick marks (or anything else) for "nord".
    assert "'EGnordTickP1'" not in text
    assert "'EGnordTickP2'" not in text


def test_plan_gets_letter_tag_only_when_name_matches():
    layout = compute_layout(_section_marker_meta())
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")], plans=[_elem("EG")],
    )
    text = render_macro(layout, proj=proj)
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP1', "
        "'Schnitt A - A Label P1', 'A', "
    ) in text
    assert "'EGSchnittAALabelP2'" in text
    # "nord" has no trailing "<letter> - <letter>" -> no label objects at all.
    assert "'EGnordLabelP1'" not in text
    assert "'EGnordLabelP2'" not in text


def test_letter_tag_perp_and_inward_offset():
    """Tag position = tick endpoint + perpendicular offset (toward the facing
    side) + a small pull back in along the tick toward its other end -- the
    formula fit from a real user-corrected .FCStd (see the constants'
    comments in freecad_macro.py)."""
    layout = compute_layout(_section_marker_meta())
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")], plans=[_elem("EG")],
    )
    text = render_macro(layout, proj=proj)
    # P1=(2.0, -1.0) m, P2=(2.0, 9.0) m -> a vertical pick (u_hat = (0, 1)),
    # perp_hat = (-1, 0) -- points left, so the half-width clearance applies
    # (perp_hat's Y is 0, so no downward drop).
    # P1: (2000 + 0*170 - 160 - 185, -1000 + 1*170 + 0) = (1655, -830).
    # P2: (2000 - 0*170 - 160 - 185, 9000 - 1*170 + 0) = (1655, 8830).
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP1', "
        "'Schnitt A - A Label P1', 'A', 1655.000, -830.000, "
    ) in text
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP2', "
        "'Schnitt A - A Label P2', 'A', 1655.000, 8830.000, "
    ) in text


def test_letter_tag_dropped_below_line_when_perp_hat_points_down():
    """When the facing side points DOWN (perp_hat's Y negative), the glyph --
    which grows upward from its insertion point -- would climb back over the
    tick line; the baseline is dropped by the letter's height so the tag sits
    below the line (real report: A - A labels too high on a plan whose
    section faces south)."""
    meta = _section_marker_meta()
    # Make "Schnitt A - A" horizontal, picked right-to-left: p1=(2,-1),
    # p2=(-8,-1) -> u_hat=(-1,0), perp_hat = (-uy, ux) = (0,-1) (points down).
    for img in meta["images"]:
        if img["name"] == "Schnitt A - A":
            img["p1_xy"], img["p2_xy"] = [2.0, -1.0], [-8.0, -1.0]
    layout = compute_layout(meta)
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")], plans=[_elem("EG")],
    )
    text = render_macro(layout, proj=proj)
    # P1=(2000,-1000): x = 2000 - 1*170 + 0 = 1830 (fx=0 -> no halfwidth);
    # y = -1000 - 160 - 250 (drop) = -1410.
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP1', "
        "'Schnitt A - A Label P1', 'A', 1830.000, -1410.000, "
    ) in text
    # P2=(-8000,-1000): x = -8000 + 170 = -7830; same y drop.
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP2', "
        "'Schnitt A - A Label P2', 'A', -7830.000, -1410.000, "
    ) in text


def test_letter_tag_halfwidth_only_when_perp_hat_points_left():
    """The extra half-width clearance only kicks in when perp_hat's X is
    negative (glyph growth would otherwise eat back into the gap) -- a
    section picked the other way (u_hat flipped -> perp_hat points right)
    gets no such correction."""
    meta = _section_marker_meta()
    # Flip "Schnitt A - A"'s pick direction: p1=(2,9), p2=(2,-1) -> u_hat=(0,-1),
    # perp_hat=(1,0) (points right) instead of the fixture's (-1, 0).
    for img in meta["images"]:
        if img["name"] == "Schnitt A - A":
            img["p1_xy"], img["p2_xy"] = [2.0, 9.0], [2.0, -1.0]
    layout = compute_layout(meta)
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")], plans=[_elem("EG")],
    )
    text = render_macro(layout, proj=proj)
    # P1=(2000,9000): l1x = 2000 + 0*110 + 1*160 = 2160 (no halfwidth subtracted).
    # P2=(2000,-1000): l2x = 2000 - 0*110 + 1*160 = 2160 too.
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP1', "
        "'Schnitt A - A Label P1', 'A', 2160.000, "
    ) in text
    assert (
        "_nest(_toprint, _upsert_text('EGSchnittAALabelP2', "
        "'Schnitt A - A Label P2', 'A', 2160.000, "
    ) in text


def test_plan_section_markers_omitted_without_include_layout():
    """No "To print" group at all for a plan with include_layout=False -- the
    marker lines are nested inside it, so they must be absent along with it."""
    layout = compute_layout(_section_marker_meta())
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        facades=[_elem("nord")], sections=[_elem("Schnitt A - A")],
        plans=[_elem("EG", include_layout=False)],
    )
    text = render_macro(layout, proj=proj)
    assert "_nest(_toprint, _upsert_text(" not in text
    assert "TickP1" not in text


def test_plan_section_markers_omitted_without_page_template():
    layout = compute_layout(_section_marker_meta())
    proj = _fake_proj(facades=[_elem("nord")], sections=[_elem("Schnitt A - A")],
                       plans=[_elem("EG")])   # page_template=None (default)
    text = render_macro(layout, proj=proj)
    assert "_nest(_toprint, _upsert_text(" not in text
    assert "TickP1" not in text


# ── LV95 origin / elevation / north on Site ──────────────────────────────────

def test_site_georef_properties_emitted_when_set(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(
        page_template="/abs/path/template.svg",
        origin_e=2600123.0, origin_n=1200456.0,
        origin_elevation=456.2, north_deg=12.5,
    )
    text = render_macro(layout, proj=proj)
    site_line = next(l for l in text.splitlines() if l.startswith("_site = "))
    assert "'OriginE': '2600123.000'" in site_line
    assert "'OriginN': '1200456.000'" in site_line
    assert "_site.Elevation = 456200.0" in text          # mm
    assert "_site.Declination = 12.5" in text


def test_site_georef_absent_when_unset(project_dir):
    """A project without the fields emits no Site georef lines at all — and
    proj=None output stays byte-identical to the pinned goldens (asserted
    separately by test_layout.py)."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout, proj=_fake_proj(page_template="/abs/tpl.svg"))
    assert "OriginE" not in text
    assert "_site.Elevation" not in text
    assert "_site.Declination" not in text


def test_zero_north_emits_no_declination(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/tpl.svg", north_deg=0.0,
                      origin_elevation=456.2)
    text = render_macro(layout, proj=proj)
    assert "_site.Elevation = 456200.0" in text
    assert "_site.Declination" not in text


# ── plan-datum north symbol + Annotations layer ──────────────────────────────

def test_plan_datums_carry_north_angle_verticals_do_not(project_dir):
    """Every plan's datum call bakes in the title-block north angle (the
    origin north symbol); facade/section datums never get one."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout, proj=_fake_proj(north_deg=12.5))
    datum_calls = [l for l in text.splitlines()
                   if l.startswith("_datum = _upsert_datum_pair(")]
    plans = [l for l in datum_calls if "'EGDatum'" in l or "'1OGDatum'" in l]
    verticals = [l for l in datum_calls if "'nordDatum'" in l or "'AADatum'" in l]
    assert len(plans) == 2 and len(verticals) == 2
    assert all("north_deg=12.5" in l for l in plans)
    assert all("north_deg" not in l for l in verticals)


def test_generated_lookups_survive_digit_leading_names(project_dir):
    """FreeCAD silently renames an internal Name that starts with a digit
    ("1OGDatum" -> "_1OGDatum"), so a plain doc.getObject(requested-name)
    finds nothing on re-run and every upsert would duplicate its object
    (verified empirically on FreeCAD 1.1.1). Every generated lookup must go
    through the _get_obj helper, which falls back to the "_"-mangled name."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout, proj=_fake_proj(page_template="/abs/tpl.svg"))
    assert "def _get_obj(name):" in text
    # No generated code may call doc.getObject directly any more -- the only
    # occurrences left must be inside _get_obj's own body/docstring.
    helper_body = text.split("def _get_obj(name):")[1].split("\ndef ")[0]
    assert text.count("doc.getObject") == helper_body.count("doc.getObject")


def test_section_line_baked_into_vertical_datum(project_dir):
    """Facade/section datums carry their section line inside the compound
    (one reference object per Level, like plans); the old standalone
    SectionLine object is no longer emitted and gets a legacy cleanup
    _remove_obj instead. Plans get neither."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    datum_calls = [l for l in text.splitlines()
                   if l.startswith("_datum = _upsert_datum_pair(")]
    plans = [l for l in datum_calls if "'EGDatum'" in l or "'1OGDatum'" in l]
    verticals = [l for l in datum_calls if "'nordDatum'" in l or "'AADatum'" in l]
    assert len(plans) == 2 and len(verticals) == 2
    assert all("section_line=(" in l for l in verticals)
    assert all("section_line" not in l for l in plans)
    assert "_sl = _upsert_line(" not in text
    assert "_remove_obj('nordSectionLine')" in text
    assert "_remove_obj('AASectionLine')" in text


def test_plan_datum_north_symbol_defaults_to_plus_y(project_dir):
    """No proj at all still emits the symbol (it marks the rotation origin),
    pointing project +Y (north_deg=0.0)."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert "'EGDatum'" in text
    assert text.count("north_deg=0.0") == 2          # the two plans


def test_origin_and_z0_annotations_emitted(project_dir):
    """With Site origin fields set, every plan gets an LV95 origin Draft::Text
    next to its north symbol (filed in its Level, Datum layer) and the Z0
    line gets its altitude text; with the fields unset, the macro instead
    emits _remove_by_key cleanups so a stale annotation never survives."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(origin_e=2753295.017, origin_n=1179893.654,
                      origin_elevation=600.0)
    text = render_macro(layout, proj=proj)
    assert ("_upsert_text('EGOriginText', 'EG Origin', "
            "[\"E 2'753'295.02\", \"N 1'179'893.65\", "
            "'+/- 0.00 = 600 m ü. M.']") in text
    assert "_upsert_text('1OGOriginText', '1. OG Origin', " in text
    assert "'Z0Text', 'Z0 Altitude', '+/- 0.00 = 600 m ü. M.'" in text
    # half the letter tags' em (user request): every annotation call
    # overrides tag_h; the letter tags themselves keep the 3.5 default
    assert text.count("tag_h=1.75") == 3          # 2 plans + Z0
    assert "_remove_by_key('EGOriginText')" not in text
    assert "_remove_by_key('Z0Text')" not in text

    plain = render_macro(layout, proj=_fake_proj())
    assert "_upsert_text('EGOriginText'" not in plain
    assert "'Z0Text'" not in plain.replace("_remove_by_key('Z0Text')", "")
    assert "_remove_by_key('EGOriginText')" in plain
    assert "_remove_by_key('1OGOriginText')" in plain
    assert "_remove_by_key('Z0Text')" in plain


def test_annotations_layer_created(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    text = render_macro(layout)
    assert ("_layer_annotations = _upsert_layer('Annotations', "
            "(0.0, 0.0, 0.0), 2.0, 'Solid')") in text


# ── per-kind template variants on pages ──────────────────────────────────────

def test_pages_use_per_kind_template_variants(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/path/template.svg")
    variants = {"plan": "/v/tpl_plan.svg", "other": "/v/tpl_elev.svg"}
    text = render_macro(layout, proj=proj, template_variants=variants)
    tpl_by_page = {}
    for line in text.splitlines():
        if line.startswith("_page = _upsert_page("):
            parts = line.split("'")
            tpl_by_page[parts[1]] = "/v/tpl_plan.svg" if "tpl_plan" in line \
                else ("/v/tpl_elev.svg" if "tpl_elev" in line else None)
    assert tpl_by_page == {
        "nordPage": "/v/tpl_elev.svg", "AAPage": "/v/tpl_elev.svg",
        "EGPage": "/v/tpl_plan.svg", "1OGPage": "/v/tpl_plan.svg",
    }


def test_generate_macro_derives_variants_from_real_template(project_dir):
    """End-to-end: generate_macro derives the two variant SVGs into the
    sections folder and the pages reference them instead of the source."""
    real_template = (Path(__file__).parent.parent
                     / "cloud2section" / "resources" / "ScanArc_Template_A3.svg")
    proj = _fake_proj(page_template=real_template, north_deg=20.0)
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out,
                              proj=proj)
    assert warnings == []
    plan_svg = project_dir / "sections" / "ScanArc_Template_A3_plan.svg"
    elev_svg = project_dir / "sections" / "ScanArc_Template_A3_elev.svg"
    assert plan_svg.is_file() and elev_svg.is_file()
    text = out.read_text(encoding="utf-8")
    assert repr(str(plan_svg)) in text
    assert repr(str(elev_svg)) in text
    assert repr(str(real_template)) not in text   # pages never use the source


def test_generate_macro_missing_template_passes_through(project_dir):
    """A page_template that doesn't exist on disk falls back to the literal
    path (same contract as before variants existed) plus a warning."""
    proj = _fake_proj(page_template="/abs/path/template.svg")
    out = project_dir / "out.FCMacro"
    warnings = generate_macro(project_dir / "sections" / "sections.json", out,
                              proj=proj)
    assert any("template not found" in w for w in warnings)
    assert "'/abs/path/template.svg'" in out.read_text(encoding="utf-8")


def test_site_lat_long_from_lv95(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/tpl.svg",
                      origin_e=2600000.0, origin_n=1200000.0)
    text = render_macro(layout, proj=proj)
    # Old Bern observatory: 46.951°N / 7.439°E (swisstopo reference point).
    assert "_site.Latitude = 46.951081" in text
    assert "_site.Longitude = 7.438637" in text


def test_site_lat_long_absent_without_full_pair(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/tpl.svg", origin_e=2600000.0)
    text = render_macro(layout, proj=proj)
    assert "_site.Latitude" not in text and "_site.Longitude" not in text


# ── page background image + Print Frame removed (v0.24.0) ────────────────────

def test_pages_emit_no_frame_or_image_view(project_dir):
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/tpl.svg")
    text = render_macro(layout, proj=proj)
    assert "_upsert_frame" not in text
    assert "_upsert_image_view" not in text
    assert "PrintFrame'," not in text          # no creation call anywhere


def test_pages_clean_up_legacy_frame_and_image_view(project_dir):
    """Re-running against a document built by an older macro version must
    delete the objects this version no longer emits."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    proj = _fake_proj(page_template="/abs/tpl.svg")
    text = render_macro(layout, proj=proj)
    assert "_remove_obj('EGPageImage')" in text
    assert "_remove_obj('EGPrintFrame')" in text
    assert "_remove_obj('nordPageImage')" in text


def test_legacy_project_building_name_is_ignored(tmp_path):
    """A TOML from before v0.67.2 may still carry a project-level
    `building_name`; it must neither load nor reach the macro (FreeCAD's
    Building object stays blank), and the GUI must not write it back."""
    from cloud2section.project import load_project
    from cloud2section.gui_toml import _load_state_from_toml, _write_toml
    (tmp_path / "P.toml").write_text(
        '[project]\nname = "P"\noutput_dir = "sections"\nbuilding_name = "Old House"\n'
        '[[clouds]]\nname = "a"\npath = "a.laz"\n'
        '[[facades]]\nname = "Nordfassade"\nbuilding = "Stall"\npoints = [[0, 0], [1, 0]]\n'
    )
    proj = load_project(tmp_path / "P.toml")
    assert not hasattr(proj, "building_name")
    assert proj.facades[0].building == "Stall"

    state = _load_state_from_toml(tmp_path / "P.toml")
    _write_toml(state, tmp_path / "Q.toml")
    text = (tmp_path / "Q.toml").read_text()
    assert "building_name" not in text and "Old House" not in text
    assert load_project(tmp_path / "Q.toml").facades[0].building == "Stall"
