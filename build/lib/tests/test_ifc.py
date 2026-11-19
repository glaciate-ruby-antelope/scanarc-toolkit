"""IFC export tests: hierarchy + geometry readback via ifcopenshell."""

import json
from pathlib import Path

import pytest

ifcopenshell = pytest.importorskip("ifcopenshell")
import ifcopenshell.validate                  # noqa: E402

from click.testing import CliRunner          # noqa: E402
from PIL import Image                         # noqa: E402

from cloud2section.cli import main as cli_main        # noqa: E402
from cloud2section.ifc_export import write_ifc        # noqa: E402
from cloud2section.layout import load_layout          # noqa: E402

DATA = Path(__file__).parent / "data"


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    sections = tmp_path / "sections"
    sections.mkdir()
    meta = json.loads((DATA / "layout_fixture.json").read_text())
    for img in meta["images"]:
        png = sections / (Path(img["filepath"]).name)
        Image.new("RGB", (4, 3), "white").save(png)
        img["filepath"] = str(png)
    (sections / "sections.json").write_text(json.dumps(meta), encoding="utf-8")
    return tmp_path


def _write(project_dir) -> Path:
    layout = load_layout(project_dir / "sections" / "sections.json")
    out = project_dir / "Test_House.ifc"
    warnings = write_ifc(layout, out)
    assert warnings == []
    return out


def test_ifc_accepts_transparent_la_mode_png(project_dir):
    """A transparent_background project renders 'LA' (xray) / 'RGBA'
    (surface) PNGs instead of 'L'/'RGB'. write_ifc references the PNG by URL
    (IfcImageTexture.URLReference) -- it never decodes pixels -- so this
    should be a total non-issue, but confirm end to end rather than assume."""
    png = project_dir / "sections" / "nord.png"
    Image.new("LA", (4, 3), (255, 128)).save(png)
    out = _write(project_dir)
    f = ifcopenshell.open(out)
    textures = f.by_type("IfcImageTexture")
    assert any(png.name in t.URLReference for t in textures)

    logger = ifcopenshell.validate.json_logger()
    ifcopenshell.validate.validate(f, logger)
    assert logger.statements == []


def test_ifc_hierarchy(project_dir):
    f = ifcopenshell.open(_write(project_dir))
    assert f.schema == "IFC4"
    project = f.by_type("IfcProject")[0]
    assert project.Name == "Test House"

    site = f.by_type("IfcSite")[0]
    building = f.by_type("IfcBuilding")[0]
    assert site.Name == "Site" and building.Name == "Test House"
    # project ⊃ site ⊃ building
    aggs = {(r.RelatingObject, tuple(r.RelatedObjects))
            for r in f.by_type("IfcRelAggregates")}
    assert any(r == project and site in objs for r, objs in aggs)
    assert any(r == site and building in objs for r, objs in aggs)

    storeys = {s.Name: s for s in f.by_type("IfcBuildingStorey")}
    assert set(storeys) == {"nord", "AA", "EG", "1. OG"}
    assert storeys["nord"].Description == "facade"
    assert storeys["EG"].Description == "plan"
    assert any(r == building and set(objs) == set(storeys.values())
               for r, objs in aggs)


def test_ifc_storey_contents(project_dir):
    f = ifcopenshell.open(_write(project_dir))
    contained = {}
    for rel in f.by_type("IfcRelContainedInSpatialStructure"):
        contained.setdefault(rel.RelatingStructure.Name,
                             []).extend(rel.RelatedElements)

    nord = {e.Name for e in contained["nord"]}
    assert nord == {"nord Image", "nord Datum A", "nord Datum B",
                    "nord Section Line"}
    eg = {e.Name for e in contained["EG"]}
    assert eg == {"EG Image", "EG Datum A", "EG Datum B"}   # plans: no line
    # Z0 lives at building level
    building = f.by_type("IfcBuilding")[0]
    assert {e.Name for e in contained[building.Name]} == {"Z0 Level"}


def test_ifc_image_quad_and_texture(project_dir):
    f = ifcopenshell.open(_write(project_dir))
    layout = load_layout(project_dir / "sections" / "sections.json")
    eg = next(el for el in layout.elements if el.name == "EG")

    quads = [p for p in f.by_type("IfcBuildingElementProxy")
             if p.Name == "EG Image"]
    assert len(quads) == 1
    faceset = quads[0].Representation.Representations[0].Items[0]
    assert faceset.is_a("IfcTriangulatedFaceSet")
    coords = faceset.Coordinates.CoordList
    xs = [c[0] for c in coords]; ys = [c[1] for c in coords]
    assert min(xs) == pytest.approx(eg.image.cx - eg.image.xsize / 2)
    assert max(ys) == pytest.approx(eg.image.cy + eg.image.ysize / 2)

    textures = {t.URLReference for t in f.by_type("IfcImageTexture")}
    assert "sections/EG.png" in textures
    # texture map bound to the quad
    tmaps = [m for m in f.by_type("IfcIndexedTriangleTextureMap")
             if m.MappedTo == faceset]
    assert len(tmaps) == 1
    # document reference fallback on the storey
    docrels = f.by_type("IfcRelAssociatesDocument")
    locs = {r.RelatingDocument.Location for r in docrels}
    assert "sections/EG.png" in locs


def test_ifc_oversized_image_gets_tiled_quads(project_dir, monkeypatch):
    """An oversized render is split into several lossless quads (see
    layout.compute_image_tiles) instead of one -- the storey's own
    IfcDocumentReference must still point at the original full-resolution
    PNG, never a tile crop, so full quality is reachable even when the
    quads were split."""
    import cloud2section.layout as layout_mod
    monkeypatch.setattr(layout_mod, "_CAD_TEXTURE_PIXEL_BUDGET", 8)  # px

    class _Proj:
        tile_big_png = True

    layout = load_layout(project_dir / "sections" / "sections.json")
    out = project_dir / "Test_House.ifc"
    warnings = write_ifc(layout, out, proj=_Proj())
    assert any("nord" in w and "lossless" in w for w in warnings)
    f = ifcopenshell.open(out)

    quads = [p for p in f.by_type("IfcBuildingElementProxy")
             if p.Name.startswith("nord Image")]
    assert len(quads) == 6                    # 3x3 world-lattice grid (6 non-empty
                                                # at this coarse a resolution), see
                                                # test_dxf/test_freecad_macro
    assert all(q.Name != "nord Image" for q in quads)   # each tile-suffixed

    textures = {t.URLReference for t in f.by_type("IfcImageTexture")}
    assert any("nord_cadtile_r4_c0.png" in t for t in textures)
    assert "sections/nord.png" not in textures

    docrels = f.by_type("IfcRelAssociatesDocument")
    locs = {r.RelatingDocument.Location for r in docrels}
    assert "sections/nord.png" in locs         # doc-link: always the original


def test_ifc_units_mm(project_dir):
    f = ifcopenshell.open(_write(project_dir))
    length = [u for u in f.by_type("IfcSIUnit")
              if u.UnitType == "LENGTHUNIT"][0]
    assert length.Prefix == "MILLI"


def test_cli_export_ifc(project_dir):
    toml = project_dir / "Test.toml"
    toml.write_text(
        '[project]\nname = "Test House"\noutput_dir = "sections"\n'
        'las_file = "fake.laz"\n',
        encoding="utf-8",
    )
    (project_dir / "fake.laz").touch()
    res = CliRunner().invoke(cli_main, ["export", "ifc", str(toml)])
    assert res.exit_code == 0, res.output
    assert (project_dir / "Test_House.ifc").is_file()
    assert "IFC →" in res.output


# ── georeferencing (LV95 origin / elevation / north) ────────────────────────

def _georef_proj(**over):
    from types import SimpleNamespace
    defaults = dict(origin_e=2600000.0, origin_n=1200000.0,
                    origin_elevation=456.2, north_deg=12.5)
    defaults.update(over)
    return SimpleNamespace(**defaults)


def _model_context(f):
    return [c for c in f.by_type("IfcGeometricRepresentationContext")
            if c.ContextType == "Model"
            and not c.is_a("IfcGeometricRepresentationSubContext")][0]


def test_no_proj_stays_ungeoreferenced(project_dir):
    f = ifcopenshell.open(_write(project_dir))
    assert list(f.by_type("IfcMapConversion")) == []
    assert list(f.by_type("IfcProjectedCRS")) == []
    site = f.by_type("IfcSite")[0]
    assert site.RefElevation is None and site.RefLatitude is None


def test_georeferenced_output(project_dir):
    import math
    layout = load_layout(project_dir / "sections" / "sections.json")
    out = project_dir / "geo.ifc"
    assert write_ifc(layout, out, proj=_georef_proj()) == []
    f = ifcopenshell.open(str(out))

    crs = f.by_type("IfcProjectedCRS")[0]
    assert crs.Name == "EPSG:2056"
    assert crs.MapUnit.Name == "METRE" and crs.MapUnit.Prefix is None

    mc = f.by_type("IfcMapConversion")[0]
    assert mc.Eastings == pytest.approx(2600000.0)
    assert mc.Northings == pytest.approx(1200000.0)
    assert mc.OrthogonalHeight == pytest.approx(456.2)
    assert mc.Scale == pytest.approx(0.001)            # local mm -> map m
    theta = math.radians(12.5)
    assert mc.XAxisAbscissa == pytest.approx(math.cos(theta))
    assert mc.XAxisOrdinate == pytest.approx(math.sin(theta))

    tn = _model_context(f).TrueNorth
    assert tn.DirectionRatios[0] == pytest.approx(math.sin(theta))
    assert tn.DirectionRatios[1] == pytest.approx(math.cos(theta))

    site = f.by_type("IfcSite")[0]
    assert site.RefElevation == pytest.approx(456200.0)   # project units: mm
    # 2600000/1200000 is the old Bern observatory: 46.951°N, 7.439°E.
    assert site.RefLatitude[0] == 46 and site.RefLatitude[1] == 57
    assert site.RefLongitude[0] == 7 and site.RefLongitude[1] == 26


def test_georeferenced_output_validates(project_dir):
    from ifcopenshell import validate
    layout = load_layout(project_dir / "sections" / "sections.json")
    out = project_dir / "geo.ifc"
    write_ifc(layout, out, proj=_georef_proj())
    logger = validate.json_logger()
    validate.validate(ifcopenshell.open(str(out)), logger)
    assert logger.statements == []


def test_lv95_to_wgs84_bern():
    from cloud2section.project import lv95_to_wgs84
    lat, lon = lv95_to_wgs84(2600000.0, 1200000.0)
    assert lat == pytest.approx(46.95108, abs=1e-4)
    assert lon == pytest.approx(7.43864, abs=1e-4)


def test_length_unit_stays_mm_with_georef(project_dir):
    """The map unit (metre) must not displace the project's mm length unit."""
    layout = load_layout(project_dir / "sections" / "sections.json")
    out = project_dir / "geo.ifc"
    write_ifc(layout, out, proj=_georef_proj())
    f = ifcopenshell.open(str(out))
    assigned = f.by_type("IfcUnitAssignment")[0].Units
    lengths = [u for u in assigned if u.is_a("IfcSIUnit")
               and u.UnitType == "LENGTHUNIT"]
    assert [u.Prefix for u in lengths] == ["MILLI"]
