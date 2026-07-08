"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images as
Image::ImagePlane objects inside a BIM (Arch) hierarchy, in a flat 2D drafting
layout at Z=-10cm.

BIM hierarchy
-------------
    Site
     └ Building (<project name>)
        ├ Plans     (group)
        │   └ <Level per plan>     : image + 2 datums
        ├ Facades   (group)
        │   └ <Level per facade>   : image + 2 datums + section line
        └ Sections  (group)
            └ <Level per section>  : image + 2 datums + section line

Each Level is an Arch ``BuildingPart``.  Double-clicking a Level activates it,
so any Draft/BIM geometry the user draws afterwards is filed inside that Level
automatically — this is the grouping benefit of the BIM workbench over Draft.
Plans are flagged as IFC "Building Storey"; facades/sections stay generic Levels.

The three intermediate groups (Plans / Facades / Sections) are plain
``App::DocumentObjectGroup`` containers, emitted only for the types present.

Flat layout (unchanged from the Draft version)
----------------------------------------------
All images are placed on the XY plane (top working plane) at Z=-100mm, in three
bands (top view, bottom -> top in Y):

Band 1 — Floor plans at their real-world XY centre, so the cloud origin (0,0)
maps to FreeCAD (0,0).  Multiple plans stack (toggle visibility).  Each plan
carries its two corner datums.

Band 2 — For every facade/section: its two datum crosses (the plan's corner
datums rigidly mapped into this element's frame) plus its section line (the
P1->P2 pick laid horizontal on a shared centreline = the section-plane level).

Band 3 — For every facade/section: the rendered image, sitting directly above
its band-2 column (same X), with floor (Z=0) at the bottom.  All images share
the same Z=0 level so the same Y is the same real-world height on every image.
A single black "Z0 Level" line marks Z=0 across the band.

Every Level contains exactly one image and two datum points (plans), plus a
section line (facades/sections).  A datum is a black cross (two 4 m lines
through the centre) with a single centre vertex as the snap target.  Because the
mapping that lays a section line horizontal is rigid, |A-B| is identical on the
plan and on the section, so the two datum pairs share separation and can be
overlaid by rotation.

Workflow — align a plan Level to a facade/section:
  1. Duplicate the plan Level (Ctrl+D).
  2. Draft Move: snap plan-copy "Datum A" onto the section's "Datum A".
  3. Draft Rotate around A: align plan-copy "Datum B" to the section's "Datum B".
  4. The plan copy lands exactly aligned to that section's plane.
"""

from pathlib import Path

from PIL import Image

# Layout math (band placement, scale, datum/section-line positions) lives in
# layout.py so the DXF/IFC exporters share it; the constants are re-exported
# here for back-compat.
from .layout import (          # noqa: F401  (re-exports)
    _Z_FLAT_MM, _CROSS_OFFSET_MM, _GAP_BETWEEN_MM, _GAP_PLAN_MM,
    _DATUM_ARM_MM, _REF_SIZE_MM, _MIN_SCALE,
    _ident, Layout, load_layout,
)

# Our renders are large but trusted local files; PIL's decompression-bomb
# limit (~89 MP) is below a routine 2 mm/px facade render.
Image.MAX_IMAGE_PIXELS = None

# FreeCAD's Image workbench loads via the same Qt image machinery as QCAD/
# LibreCAD (see dxf_export._CAD_DECODE_BUDGET) and hits the same ~128 MB
# decoded-image allocation ceiling -- an oversized ImagePlane silently shows
# as a blank/white rectangle instead of erroring, which is what motivated
# this budget in the first place. Stay safely under it.
_CAD_DECODE_BUDGET = 96 * 1024 * 1024

# Standard architectural scale ratios (1:N) used to suggest a starting print
# scale for a newly-generated TechDraw page (see `_suggest_scale`).
_STANDARD_SCALES = (10, 20, 25, 50, 75, 100, 125, 150, 200, 250, 500, 750, 1000)


def _decoded_bytes(size: tuple[int, int], mode: str) -> int:
    """Estimate the decoded in-memory size FreeCAD's image loader will allocate."""
    w, h = size
    return w * h * (1 if mode in ("L", "1") else 4)


def _prepare_image(filepath: str, warnings: list[str], owner: str) -> str:
    """Path the macro should reference for this image.

    Returns `filepath` unchanged when it fits the decode budget, or is
    missing/unreadable (`_upsert_plane` already reports that case at macro-
    execution time, so nothing changes here). Otherwise writes (or reuses) a
    downsampled `<stem>_fcview.png` sidecar next to it and returns that path
    instead -- same convention as dxf_export's `_dxfview.png`. The full-
    resolution PNG is left untouched.
    """
    src = Path(filepath)
    try:
        with Image.open(src) as im:
            size, mode = im.size, im.mode
    except OSError:
        return filepath
    if _decoded_bytes(size, mode) <= _CAD_DECODE_BUDGET:
        return filepath
    scale = (_CAD_DECODE_BUDGET / _decoded_bytes(size, mode)) ** 0.5
    new_size = (max(1, int(size[0] * scale)), max(1, int(size[1] * scale)))
    sidecar = src.with_name(src.stem + "_fcview.png")
    if not sidecar.is_file() or sidecar.stat().st_mtime < src.stat().st_mtime:
        with Image.open(src) as im:
            im.resize(new_size, Image.Resampling.LANCZOS).save(sidecar)
    warnings.append(
        f"{owner}: {src.name} ({size[0]}x{size[1]}) exceeds what FreeCAD's "
        f"Image workbench can reliably display — macro references a "
        f"downsampled copy {sidecar.name} ({new_size[0]}x{new_size[1]}); the "
        "full-resolution PNG is unchanged."
    )
    return str(sidecar)


def _suggest_scale(width_mm: float, height_mm: float,
                    usable_w_mm: float = 350.0, usable_h_mm: float = 250.0) -> str:
    """Largest standard scale ("1 : N") that fits width/height into a nominal
    usable print area. A starting suggestion only -- no view exists on the
    page yet to measure against the real template's actual drawing area."""
    for n in _STANDARD_SCALES:
        if width_mm / n <= usable_w_mm and height_mm / n <= usable_h_mm:
            return f"1 : {n}"
    return f"1 : {_STANDARD_SCALES[-1]}"


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD BIM import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Builds a BIM (Arch) hierarchy:
#   Site
#    └ Building (<project>)
#       ├ Plans      (group) → one Level per plan      (image + 2 datums)
#       ├ Facades    (group) → one Level per facade    (image + 2 datums + line)
#       └ Sections   (group) → one Level per section   (image + 2 datums + line)
#
# Each Level is an Arch BuildingPart: double-click it to activate, then draw —
# your Draft/BIM lines land inside that Level automatically.
#
# Layout is unchanged from the Draft version: every image is flat on XY at
# Z=-100 mm, in three bands (plans / datums+section-lines / images), with the
# same real-world height on the same Y across all facades and sections.
# A black "Z0 Level" line marks Z=0 across the image band.
#
# Align a plan Level to a facade/section (datum crosses share |A-B|):
#   1. Duplicate the plan Level.  2. Draft Move: snap its Datum A -> section Datum A.
#   3. Draft Rotate around A: align Datum B -> section Datum B.

import os
import Part
import FreeCAD
try:
    import FreeCADGui
except ImportError:                           # headless (freecadcmd)
    FreeCADGui = None

try:
    import Arch
except Exception as exc:                      # pragma: no cover - runs in FreeCAD
    Arch = None
    FreeCAD.Console.PrintError(
        "[cloud2section] Arch/BIM workbench not available: %s\\n"
        "  Enable the BIM workbench, then re-run this macro.\\n" % exc)

doc = FreeCAD.activeDocument()
if doc is None:
    doc = FreeCAD.newDocument("Sections")


def _find_arch(label):
    """An existing Arch container (Site/Building/Level) with this Label, if any.
    Arch objects carry an IfcType property; images/datums/lines do not — so a
    Level never collides with same-named geometry placed inside it."""
    for o in doc.Objects:
        if getattr(o, "Label", None) == label and hasattr(o, "IfcType"):
            return o
    return None


def _upsert_site(label):
    obj = _find_arch(label)
    if obj is None and Arch is not None:
        obj = Arch.makeSite()
    if obj is not None:
        obj.Label = label
    return obj


def _upsert_building(label):
    obj = _find_arch(label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuilding()
    if obj is not None:
        obj.Label = label
    return obj


def _upsert_level(label, storey=False):
    """Arch BuildingPart used as a grouping/drawing container (a BIM Level).
    Returns (obj, created) -- created is True only the first time this Level's
    Label is seen, so callers can seed once-only content (e.g. a tracing
    placeholder) without resurrecting it after the user deletes it."""
    obj = _find_arch(label)
    created = obj is None
    if obj is None and Arch is not None:
        obj = Arch.makeBuildingPart()
    if obj is not None:
        obj.Label = label
        if storey:
            try:
                obj.IfcType = "Building Storey"
            except Exception:
                pass
    return obj, created


def _upsert_group(name, label):
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("App::DocumentObjectGroup", name)
    obj.Label = label
    return obj


def _upsert_plane(name, label, filepath, cx_mm, cy_mm, cz_mm,
                  xsize_mm, ysize_mm, alpha_deg=0.0):
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
    obj.Label     = label
    obj.ImageFile = filepath
    obj.XSize     = xsize_mm
    obj.YSize     = ysize_mm
    rot = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), alpha_deg)
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(cx_mm, cy_mm, cz_mm), rot)
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.Transparency = 0
            obj.ViewObject.Selectable   = False
        except Exception:
            pass
    return obj


def _upsert_line(name, label, x1, y1, x2, y2, cz_mm,
                 color=(0.0, 0.0, 0.0), width=2.0):
    """Coloured line between two XY positions."""
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeLine(
        FreeCAD.Vector(x1, y1, cz_mm),
        FreeCAD.Vector(x2, y2, cz_mm))
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor = color
            obj.ViewObject.LineWidth = width
        except Exception:
            pass
    return obj


def _upsert_datum(name, label, cx_mm, cy_mm, cz_mm, arm_mm={datum_r}):
    """Black cross (one horizontal + one vertical line through the centre) with a
    centre vertex as the snap point. Each line is 2*arm_mm long. Snap to the centre
    via endpoint snap (the lone vertex) or the lines' intersection."""
    c = FreeCAD.Vector(cx_mm, cy_mm, cz_mm)
    hx = FreeCAD.Vector(arm_mm, 0, 0)
    vy = FreeCAD.Vector(0, arm_mm, 0)
    hline = Part.makeLine(c.sub(hx), c.add(hx))
    vline = Part.makeLine(c.sub(vy), c.add(vy))
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.Compound([hline, vline, Part.Vertex(c)])
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor  = (0.0, 0.0, 0.0)
            obj.ViewObject.LineWidth  = 2.0
            obj.ViewObject.PointColor = (0.0, 0.0, 0.0)
            obj.ViewObject.PointSize  = 6.0
        except Exception:
            pass
    return obj


def _upsert_rect(name, label, cx_mm, cy_mm, cz_mm, xsize_mm, ysize_mm):
    """Thin rectangle the size of the rendered image -- an optional tracing
    guide inside a "To print" group. Only ever invoked once per element (by
    the caller's created-guard); never touched again, so deleting it sticks."""
    hx, hy = xsize_mm / 2.0, ysize_mm / 2.0
    c = FreeCAD.Vector(cx_mm, cy_mm, cz_mm)
    pts = [
        c + FreeCAD.Vector(-hx, -hy, 0),
        c + FreeCAD.Vector(hx, -hy, 0),
        c + FreeCAD.Vector(hx, hy, 0),
        c + FreeCAD.Vector(-hx, hy, 0),
    ]
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makePolygon(pts + [pts[0]])
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor = (1.0, 0.0, 0.0)
            obj.ViewObject.LineWidth = 1.0
        except Exception:
            pass
    return obj


def _upsert_page(name, label, template_path, editable_texts):
    """Get-or-create a TechDraw page bound to an SVG title-block template,
    refreshing its editable text fields (see freecad:editable in the SVG).
    Starts with no Views -- the user assembles the actual drawing by hand."""
    tmpl_name = name + "Template"
    tmpl = doc.getObject(tmpl_name)
    if tmpl is None:
        tmpl = doc.addObject("TechDraw::DrawSVGTemplate", tmpl_name)
    tmpl.Template = template_path
    tmpl.Label = label + " Template"
    page = doc.getObject(name)
    if page is None:
        page = doc.addObject("TechDraw::DrawPage", name)
    page.Template = tmpl
    page.Label = label
    try:
        current = dict(tmpl.EditableTexts)
        current.update(editable_texts)
        tmpl.EditableTexts = current
    except Exception as exc:
        FreeCAD.Console.PrintError(
            f"[cloud2section] Could not set template fields on {label}: {exc}\\n")
    return page


def _nest(parent, *children):
    """File children into a group-like parent (Site / Building / group / Level)."""
    if parent is None:
        return
    for c in children:
        if c is None:
            continue
        try:
            if c not in parent.Group:
                parent.addObject(c)
        except Exception:
            try:
                Arch.addComponents(c, parent)
            except Exception:
                pass

'''

_MACRO_FOOTER = '''\

doc.recompute()
if FreeCAD.GuiUp and FreeCADGui is not None:
    try:
        FreeCADGui.activeDocument().activeView().viewTop()
        FreeCADGui.SendMsgToActiveView("ViewFit")
    except Exception:
        pass
FreeCAD.Console.PrintMessage(
    "[cloud2section] Done — {n} image(s) loaded into Site > Building.\\n"
    "  Plans / Facades / Sections groups, each holding Level objects (BuildingParts).\\n"
    "  Double-click a Level to activate it, then draw — your lines land inside it.\\n"
    "  Z0 Level line = Z=0 across the image band.\\n"
    "  Align plan to section: duplicate plan Level -> Move Datum A -> Rotate Datum B.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path, proj=None) -> list[str]:
    """Read sections.json and write a FreeCAD BIM macro to macro_path.

    Returns any oversized-image sidecar warnings (see `_prepare_image`).
    `proj` (a `project.Project`), if given and has `page_template` set, adds a
    TechDraw print page + an empty "To print" group per element.
    """
    layout = load_layout(metadata_path)
    warnings: list[str] = []
    macro_path.write_text(render_macro(layout, warnings, proj), encoding="utf-8")
    return warnings


def render_macro(layout: Layout, warnings: list[str] | None = None, proj=None) -> str:
    """Emit the macro text for a computed Layout (pure string builder).

    Appends any oversized-image sidecar notices to `warnings` if given (see
    `_prepare_image`) -- the macro then references the downsampled sidecar
    instead of the full-resolution PNG for that element.

    `proj`, if given and has a truthy `page_template`, additionally emits (per
    element) a TechDraw page bound to that SVG template with its title-block
    fields filled from `proj` + the element's own name, plus an empty "To
    print" group (optionally seeded once with a tracing-guide rectangle) for
    the user's own hand-drafted content. `proj=None` (the default) leaves the
    per-element output byte-identical to before this feature existed.
    """
    if warnings is None:
        warnings = []
    page_template = str(proj.page_template) if proj and proj.page_template else None
    header = _MACRO_HEADER.replace("{datum_r}", f"{layout.arm:.1f}")
    lines  = [header]

    # ── BIM hierarchy: Site > Building > type groups ──────────────────────────
    lines.append("# ── Site > Building")
    lines.append(f"_site = _upsert_site('Site')")
    lines.append(f"_building = _upsert_building({repr(layout.project)})")
    lines.append("_nest(_site, _building)")
    lines.append("")

    # Plans / Facades / Sections groups under the Building; each Level (one per
    # image) is filed under the group matching its type. Only emit folders present.
    _FOLDERS = {
        "plan":    ("FolderPlans",    "Plans",    "_folder_plans"),
        "facade":  ("FolderFacades",  "Facades",  "_folder_facades"),
        "section": ("FolderSections", "Sections", "_folder_sections"),
    }
    present_types = {el.kind for el in layout.elements}
    lines.append("# ── Type groups under the Building (Plans / Facades / Sections)")
    for t in ("plan", "facade", "section"):
        if t in present_types:
            gname, glabel, gvar = _FOLDERS[t]
            lines.append(f"{gvar} = _upsert_group({repr(gname)}, {repr(glabel)})")
            lines.append(f"_nest(_building, {gvar})")
    lines.append("")

    for el in layout.elements:
        img, da, db, sl = el.image, el.datum_a, el.datum_b, el.section_line

        lines.append(f"# ── {el.name}")
        # The Level (BuildingPart) is the per-element container the user draws into.
        lines.append(
            f"_level, _level_created = _upsert_level({repr(el.name)}, "
            f"storey={el.kind == 'plan'})"
        )
        macro_filepath = _prepare_image(img.filepath, warnings, el.name)
        lines.append(
            f"_img = _upsert_plane({repr(img.name)}, {repr(img.label)}, "
            f"{repr(macro_filepath)}, "
            f"{img.cx:.3f}, {img.cy:.3f}, {img.cz:.1f}, "
            f"{img.xsize:.3f}, {img.ysize:.3f})"
        )
        lines.append(
            f"_da = _upsert_datum({repr(da.name)}, {repr(da.label)}, "
            f"{da.cx:.3f}, {da.cy:.3f}, {da.cz:.1f})"
        )
        lines.append(
            f"_db = _upsert_datum({repr(db.name)}, {repr(db.label)}, "
            f"{db.cx:.3f}, {db.cy:.3f}, {db.cz:.1f})"
        )
        if sl is None:
            lines.append(f"_nest(_level, _img, _da, _db)")
        else:
            lines.append(
                f"_sl = _upsert_line({repr(sl.name)}, {repr(sl.label)}, "
                f"{sl.x1:.3f}, {sl.y1:.3f}, {sl.x2:.3f}, {sl.y2:.3f}, "
                f"{sl.z:.1f}, {sl.color!r}, {sl.width})"
            )
            lines.append(f"_nest(_level, _img, _da, _db, _sl)")

        if page_template:
            base = _ident(el.name)
            toprint_name = base + "ToPrint"
            bbox_name = base + "Bbox"
            page_name = base + "Page"
            editable_texts = {
                "ProjectName":    proj.project_title,
                "ProjectStreet":  proj.project_street,
                "ProjectTown":    proj.project_town,
                "OwnerName":      proj.owner_name,
                "OwnerAddress1":  proj.owner_address1,
                "OwnerAddress2":  proj.owner_address2,
                "BuildingName":   proj.building_name,
                "PlanName":       el.name,
                "PlanType":       proj.plan_type,
                "DrawnInfo":      f"Gezeichnet von {proj.drawn_by} {proj.drawn_date}".strip(),
                "Scale":          _suggest_scale(img.xsize, img.ysize),
            }
            lines.append(
                f"_toprint = _upsert_group({repr(toprint_name)}, {repr(el.name + ' To print')})"
            )
            lines.append("_nest(_level, _toprint)")
            lines.append("if _level_created:")
            lines.append(
                f"    _upsert_rect({repr(bbox_name)}, {repr(el.name + ' Trace bbox')}, "
                f"{img.cx:.3f}, {img.cy:.3f}, {img.cz:.1f}, {img.xsize:.3f}, {img.ysize:.3f})"
            )
            lines.append(f"    _nest(_toprint, doc.getObject({repr(bbox_name)}))")
            lines.append(
                f"_page = _upsert_page({repr(page_name)}, {repr(el.name + ' Page')}, "
                f"{repr(page_template)}, {editable_texts!r})"
            )
            lines.append("_nest(_level, _page)")

        # File this Level under its type group.
        _parent_var = _FOLDERS[el.kind][2]
        lines.append(f"_nest({_parent_var}, _level)")
        lines.append("")

    # Global Z=0 reference line — filed under the Building (spans all sections).
    if layout.z0_line is not None:
        z0 = layout.z0_line
        lines.append("# ── Z0 Level: global Z=0 reference line (runs across the image band)")
        lines.append(
            f"_z0 = _upsert_line('Z0Line', 'Z0 Level', "
            f"{z0.x1:.3f}, {z0.y1:.3f}, {z0.x2:.3f}, {z0.y2:.3f}, "
            f"{z0.z:.1f})"
        )
        lines.append("_nest(_building, _z0)")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(layout.elements)))
    return "\n".join(lines)
