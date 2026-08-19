"""
IFC export of the flat section layout (IFC4, via ifcopenshell).

Reproduces the macro's hierarchy in IFC spatial structure:

    IfcProject
     └ IfcSite "Site"
        └ IfcBuilding (<project name>)
           ├ IfcBuildingStorey per element ("EG", "nord", "AA", …)
           │    ├ image quad(s) (IfcBuildingElementProxy, textured with the PNG)
           │    ├ 2 datum crosses (IfcAnnotation polylines)
           │    └ section line   (IfcAnnotation, verticals only)
           └ Z0 Level line       (IfcAnnotation, contained in the building)

IFC has no first-class raster-image entity, so each image is one or more flat
two-triangle `IfcTriangulatedFaceSet` quads at the image's sheet position,
textured via `IfcImageTexture` + `IfcIndexedTriangleTextureMap` with a URL
**relative to the IFC file** (``sections/<name>.png``) — a render too large
for most viewers to decode is split into several lossless quads instead of
one (see ``layout.compute_image_tiles``); the common case is a single quad.
Texture rendering is viewer-dependent (Bonsai/BlenderBIM renders it; many
viewers show only the quad(s)), so the storey is *also* linked to the
original full-resolution PNG (never a tile) as an `IfcDocumentReference` —
the link survives in data either way.  Each element storey's Description
carries its kind ("plan"/"facade"/"section").

All geometry is flat at z=0 in **millimetres** (project length unit = mm),
same coordinates as the DXF sheet.  Like the DXF, the IFC is a one-shot
snapshot — re-export after changing sections.

When the project carries LV95 origin / elevation / north fields (see
project.py), the file is georeferenced: IfcMapConversion + IfcProjectedCRS
"EPSG:2056" on the model context, TrueNorth, and IfcSite
RefLatitude/RefLongitude (swisstopo approximation) / RefElevation.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.georeference
import ifcopenshell.api.project
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.unit

from .layout import ElementLayout, Layout, LinePrim, compute_image_tiles
from .project import lv95_to_wgs84


def _polyline(f, ctx, points_2d):
    """IfcShapeRepresentation for one polyline (list of (x, y) mm, z=0)."""
    pts = [f.create_entity("IfcCartesianPoint", Coordinates=(float(x), float(y), 0.0))
           for x, y in points_2d]
    poly = f.create_entity("IfcPolyline", Points=pts)
    return f.create_entity(
        "IfcShapeRepresentation", ContextOfItems=ctx,
        RepresentationIdentifier="Annotation", RepresentationType="Curve3D",
        Items=[poly])


def _place(f, product, shape_reps):
    product.ObjectPlacement = f.create_entity(
        "IfcLocalPlacement",
        RelativePlacement=f.create_entity(
            "IfcAxis2Placement3D",
            Location=f.create_entity("IfcCartesianPoint",
                                     Coordinates=(0.0, 0.0, 0.0))))
    product.Representation = f.create_entity(
        "IfcProductDefinitionShape", Representations=shape_reps)


def _annotation(f, ctx, name, polylines):
    ann = ifcopenshell.api.root.create_entity(f, ifc_class="IfcAnnotation",
                                              name=name)
    reps = [_polyline(f, ctx, pl) for pl in polylines]
    _place(f, ann, reps)
    return ann


def _datum_cross_polylines(cx, cy, arm):
    return [
        [(cx - arm, cy), (cx + arm, cy)],
        [(cx, cy - arm), (cx, cy + arm)],
    ]


def _image_quad(f, ctx, el: ElementLayout, ifc_dir: Path,
                warnings: list[str], tile: bool = True):
    """One IfcBuildingElementProxy per image tile (textured two-triangle
    quad at the tile's own spot) -- an oversized render is split into
    several lossless tiles by default (see layout.compute_image_tiles;
    `tile` is the project's tile_big_png setting -- False falls back to the
    old single downsampled sidecar). The common case is a single tile
    identical to the whole element image."""
    proxies = []
    for t in compute_image_tiles(el.image, warnings, tile=tile):
        x1, y1 = t.cx - t.xsize / 2, t.cy - t.ysize / 2
        x2, y2 = t.cx + t.xsize / 2, t.cy + t.ysize / 2
        plist = f.create_entity(
            "IfcCartesianPointList3D",
            CoordList=[(x1, y1, 0.0), (x2, y1, 0.0), (x2, y2, 0.0), (x1, y2, 0.0)])
        faceset = f.create_entity(
            "IfcTriangulatedFaceSet", Coordinates=plist, Closed=False,
            CoordIndex=[(1, 2, 3), (1, 3, 4)])

        if not Path(t.filepath).is_file():
            warnings.append(f"{el.name}: image not found: {t.filepath} "
                            "(texture reference written anyway)")
        try:
            rel = os.path.relpath(t.filepath, ifc_dir)
        except ValueError:
            rel = t.filepath
        url = Path(rel).as_posix()
        texture = f.create_entity(
            "IfcImageTexture", RepeatS=False, RepeatT=False,
            Mode="MODULATE", URLReference=url)
        # Map texture corners to the quad's two triangles (PNG row 0 = top,
        # so v=0 is the image's top edge; quad point 1 = lower-left → (0, 0)
        # in IFC texture space means lower-left per ISO 10303, matching a
        # bottom-up map).
        tex_verts = f.create_entity(
            "IfcTextureVertexList",
            TexCoordsList=[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
        f.create_entity(
            "IfcIndexedTriangleTextureMap", Maps=[texture], MappedTo=faceset,
            TexCoords=tex_verts, TexCoordIndex=[(1, 2, 3), (1, 3, 4)])
        tex_style = f.create_entity("IfcSurfaceStyleWithTextures",
                                    Textures=[texture])
        # A rendering style must accompany the texture style: implementations
        # (Bonsai/BlenderBIM included) build their material from the
        # rendering entry and modulate it with the texture — without it the
        # quad stays a bare untextured surface.
        white = f.create_entity("IfcColourRgb", Red=1.0, Green=1.0, Blue=1.0)
        rendering = f.create_entity(
            "IfcSurfaceStyleRendering", SurfaceColour=white, Transparency=0.0,
            ReflectanceMethod="FLAT")
        surf_style = f.create_entity("IfcSurfaceStyle", Side="BOTH",
                                     Styles=[rendering, tex_style])
        f.create_entity("IfcStyledItem", Item=faceset, Styles=[surf_style])

        rep = f.create_entity(
            "IfcShapeRepresentation", ContextOfItems=ctx,
            RepresentationIdentifier="Body", RepresentationType="Tessellation",
            Items=[faceset])
        proxy = ifcopenshell.api.root.create_entity(
            f, ifc_class="IfcBuildingElementProxy", name=t.label)
        _place(f, proxy, [rep])
        proxies.append(proxy)
    return proxies


def _dd_to_compound(dd: float) -> list[int]:
    """Decimal degrees -> IfcCompoundPlaneAngleMeasure
    [deg, min, sec, millionth-sec], all components carrying the sign."""
    sign = -1 if dd < 0 else 1
    dd = abs(dd)
    deg = int(dd)
    rem = (dd - deg) * 60.0
    minutes = int(rem)
    rem = (rem - minutes) * 60.0
    seconds = int(rem)
    millionths = int(round((rem - seconds) * 1_000_000.0))
    return [sign * deg, sign * minutes, sign * seconds, sign * millionths]


def _georeference(f, site, origin_e, origin_n, origin_elevation, north_deg):
    """IfcMapConversion + IfcProjectedCRS (EPSG:2056) on the model context,
    plus TrueNorth and the IfcSite reference fields.

    Angle convention: `north_deg` is degrees CLOCKWISE from project +Y, so
    true north as a local direction is (sin th, cos th) and the local X axis
    expressed in map coordinates is (cos th, sin th) (check th=90°: north
    along local +X -> TrueNorth (1,0), local X pointing map-north (0,1))."""
    theta = math.radians(north_deg)
    ifcopenshell.api.georeference.add_georeferencing(f, name="EPSG:2056")
    # Map-side values are in the CRS's own MapUnit (metres); Scale converts
    # this file's local millimetres to those map metres.
    map_unit = ifcopenshell.api.unit.add_si_unit(f, unit_type="LENGTHUNIT")
    ifcopenshell.api.georeference.edit_georeferencing(
        f,
        coordinate_operation={
            "Eastings": float(origin_e) if origin_e is not None else 0.0,
            "Northings": float(origin_n) if origin_n is not None else 0.0,
            "OrthogonalHeight": (
                float(origin_elevation) if origin_elevation is not None else 0.0
            ),
            "XAxisAbscissa": math.cos(theta),
            "XAxisOrdinate": math.sin(theta),
            "Scale": 0.001,
        },
        projected_crs={
            "Name": "EPSG:2056",
            "Description": "CH1903+ / LV95",
            "GeodeticDatum": "CH1903+",
            "MapUnit": map_unit,
        },
    )
    ifcopenshell.api.georeference.edit_true_north(
        f, true_north=(math.sin(theta), math.cos(theta)))
    if origin_elevation is not None:
        site.RefElevation = float(origin_elevation) * 1000.0  # project units: mm
    if origin_e is not None and origin_n is not None:
        lat, lon = lv95_to_wgs84(float(origin_e), float(origin_n))
        site.RefLatitude = _dd_to_compound(lat)
        site.RefLongitude = _dd_to_compound(lon)


def write_ifc(layout: Layout, ifc_path: Path, proj=None) -> list[str]:
    """Write the layout as an IFC4 file. Returns human-readable warnings.

    `proj` (a `project.Project`), if given and carrying any of the LV95
    origin / elevation / north fields, georeferences the file (see
    `_georeference`); `proj=None` keeps the previous ungeoreferenced output.
    """
    warnings: list[str] = []
    f = ifcopenshell.api.project.create_file(version="IFC4")

    project = ifcopenshell.api.root.create_entity(
        f, ifc_class="IfcProject", name=layout.project)
    units = ifcopenshell.api.unit.add_si_unit(f, unit_type="LENGTHUNIT",
                                              prefix="MILLI")
    ifcopenshell.api.unit.assign_unit(f, units=[units])
    model_ctx = ifcopenshell.api.context.add_context(f, context_type="Model")
    body_ctx = ifcopenshell.api.context.add_context(
        f, context_type="Model", context_identifier="Body",
        target_view="MODEL_VIEW", parent=model_ctx)

    site = ifcopenshell.api.root.create_entity(f, ifc_class="IfcSite",
                                               name="Site")
    building = ifcopenshell.api.root.create_entity(
        f, ifc_class="IfcBuilding", name=layout.project)
    ifcopenshell.api.aggregate.assign_object(f, products=[site],
                                             relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building],
                                             relating_object=site)

    origin_e = getattr(proj, "origin_e", None) if proj else None
    origin_n = getattr(proj, "origin_n", None) if proj else None
    origin_elevation = getattr(proj, "origin_elevation", None) if proj else None
    north_deg = float(getattr(proj, "north_deg", 0.0) or 0.0) if proj else 0.0
    tile_big_png = bool(getattr(proj, "tile_big_png", False)) if proj else False
    if (any(v is not None for v in (origin_e, origin_n, origin_elevation))
            or north_deg % 360.0 != 0.0):
        _georeference(f, site, origin_e, origin_n, origin_elevation, north_deg)

    arm = layout.arm
    storeys = []
    for el in layout.elements:
        storey = ifcopenshell.api.root.create_entity(
            f, ifc_class="IfcBuildingStorey", name=el.name)
        storey.Description = el.kind
        storeys.append(storey)

        products = []
        products.extend(_image_quad(f, body_ctx, el, ifc_path.parent, warnings,
                                    tile=tile_big_png))
        products.append(_annotation(
            f, body_ctx, f"{el.name} Datum A",
            _datum_cross_polylines(el.datum_a.cx, el.datum_a.cy, arm)))
        products.append(_annotation(
            f, body_ctx, f"{el.name} Datum B",
            _datum_cross_polylines(el.datum_b.cx, el.datum_b.cy, arm)))
        if el.section_line is not None:
            sl: LinePrim = el.section_line
            products.append(_annotation(
                f, body_ctx, f"{el.name} Section Line",
                [[(sl.x1, sl.y1), (sl.x2, sl.y2)]]))
        ifcopenshell.api.spatial.assign_container(
            f, products=products, relating_structure=storey)

        # Data-level link to the full-resolution PNG, independent of texture
        # support and of any tiling above -- always the original render, not
        # a tile crop, so full quality is reachable via this reference even
        # when the quads themselves were split.
        try:
            doc_rel = os.path.relpath(el.image.filepath, ifc_path.parent)
        except ValueError:
            doc_rel = el.image.filepath
        doc = f.create_entity("IfcDocumentReference",
                              Location=Path(doc_rel).as_posix(),
                              Name=f"{el.name} render")
        f.create_entity(
            "IfcRelAssociatesDocument",
            GlobalId=ifcopenshell.guid.new(),
            RelatedObjects=[storey], RelatingDocument=doc)

    if storeys:
        ifcopenshell.api.aggregate.assign_object(
            f, products=storeys, relating_object=building)

    if layout.z0_line is not None:
        z0 = layout.z0_line
        ann = _annotation(f, body_ctx, "Z0 Level",
                          [[(z0.x1, z0.y1), (z0.x2, z0.y2)]])
        ifcopenshell.api.spatial.assign_container(
            f, products=[ann], relating_structure=building)

    f.write(str(ifc_path))
    return warnings
