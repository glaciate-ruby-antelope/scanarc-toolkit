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

import json
import math
from pathlib import Path


_Z_FLAT_MM            =  -100.0   # Z=-10 cm for all flat images
# Spacing reference values, calibrated for a project ~_REF_SIZE_MM across.  At
# generation time they are all multiplied by `scale = char_size / _REF_SIZE_MM`
# (clamped to _MIN_SCALE), so small projects stay compact and large ones spread.
_CROSS_OFFSET_MM      =   800.0   # outset from plan bbox to datum centre
_GAP_BETWEEN_MM       =  1000.0   # horizontal gap between adjacent facade columns
_GAP_PLAN_MM          =  3000.0   # vertical gap between bands
_DATUM_ARM_MM         =  2000.0   # half-length of each datum cross line (4 m line)
_REF_SIZE_MM          = 30000.0   # reference project size → scale = 1.0
_MIN_SCALE            =     0.15  # floor so tiny projects keep usable spacing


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
import FreeCADGui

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
    """Arch BuildingPart used as a grouping/drawing container (a BIM Level)."""
    obj = _find_arch(label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuildingPart()
    if obj is not None:
        obj.Label = label
        if storey:
            try:
                obj.IfcType = "Building Storey"
            except Exception:
                pass
    return obj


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
    try:
        obj.ViewObject.LineColor  = (0.0, 0.0, 0.0)
        obj.ViewObject.LineWidth  = 2.0
        obj.ViewObject.PointColor = (0.0, 0.0, 0.0)
        obj.ViewObject.PointSize  = 6.0
    except Exception:
        pass
    return obj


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


def _ident(name: str) -> str:
    """FreeCAD-safe internal object name: alphanumerics only (no spaces/_)."""
    s = "".join(ch for ch in name if ch.isalnum())
    return s or "Item"


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD BIM macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images    = meta["images"]
    proj_name = (meta.get("project") or "").strip() or "Building"
    plans     = [img for img in images if img["type"] == "plan"]
    verticals = [img for img in images if img["type"] in ("facade", "section")]

    # ── Combined bounding box of all floor plans ──────────────────────────────
    # Datum A (bottom-left) and Datum B (top-right) are shared by ALL groups.
    if plans:
        all_px_min = min(p["center_mm"][0] - p["xsize_mm"] / 2 for p in plans)
        all_px_max = max(p["center_mm"][0] + p["xsize_mm"] / 2 for p in plans)
        all_py_min = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        all_py_max = max(p["center_mm"][1] + p["ysize_mm"] / 2 for p in plans)
    else:
        # No plans: place datums at a fallback position
        all_px_min = all_px_max = all_py_min = all_py_max = 0.0

    # ── Project scale ─────────────────────────────────────────────────────────
    # All spacing (datum cross arms, band gaps, column gaps, outsets) scales with
    # the largest content dimension, so a small room stays compact and a big site
    # spreads out by the same proportions.
    extents = []
    if plans:
        extents += [all_px_max - all_px_min, all_py_max - all_py_min]
    extents += [v["xsize_mm"] for v in verticals]
    extents += [v["ysize_mm"] for v in verticals]
    char_size = max(extents) if extents else _REF_SIZE_MM
    scale = max(char_size / _REF_SIZE_MM, _MIN_SCALE)

    cross_offset = _CROSS_OFFSET_MM * scale
    gap_between  = _GAP_BETWEEN_MM  * scale
    gap_plan     = _GAP_PLAN_MM     * scale
    arm          = _DATUM_ARM_MM    * scale

    # Shared datum positions for every plan group (outset scales with the project)
    p1x = all_px_min - cross_offset   # bottom-left (Datum A)
    p1y = all_py_min - cross_offset
    p2x = all_px_max + cross_offset   # top-right (Datum B)
    p2y = all_py_max + cross_offset

    # ── Three-band layout for facades / sections ─────────────────────────────
    # Viewed from TOP (XY), increasing Y upward, three stacked bands:
    #   Band 1 (bottom): the floor plans at their real-world XY + plan datums.
    #   Band 2 (middle): per element, the two datum crosses (plan corners rigidly
    #                    mapped into this element's frame) + the section line
    #                    (the P1->P2 pick, horizontal, at the section-plane level).
    #   Band 3 (top):    per element, the rendered image + the global Z0 Level line.
    # Each element keeps ONE vertical column: its band-2 datums/line and its
    # band-3 image share the same horizontal anchor fp1_x (where P1 / u=0 lands),
    # so the image sits directly above its datums.  Columns are spaced by the full
    # datum-cross extent so adjacent crosses never overlap.
    vert_layout: list[dict] = []
    for v in verticals:
        p1 = v["p1_xy"]; p2 = v["p2_xy"]
        dx = p2[0] - p1[0]; dy = p2[1] - p1[1]
        pick_L = math.hypot(dx, dy) or 1.0
        ux, uy = dx / pick_L, dy / pick_L
        u_min  = v["u_min_m"]; u_max = v["u_max_m"]
        v_min  = v["v_min_m"]; v_max = v["v_max_m"]

        def _comp(px_mm, py_mm, _p1=p1, _ux=ux, _uy=uy):
            """World point (mm) -> (along, perp) in metres, relative to P1."""
            dxx = px_mm / 1000 - _p1[0]
            dyy = py_mm / 1000 - _p1[1]
            return (_ux * dxx + _uy * dyy, -_uy * dxx + _ux * dyy)

        uA, pA = _comp(p1x, p1y)   # plan Datum A mapped into this frame
        uB, pB = _comp(p2x, p2y)   # plan Datum B mapped into this frame

        # Horizontal extent of the column, relative to fp1_x (mm):
        # image span, section line (0..pick_L) and both datum crosses (±arm).
        left_rel  = min(u_min * 1000, 0.0, uA * 1000 - arm, uB * 1000 - arm)
        right_rel = max(u_max * 1000, pick_L * 1000, uA * 1000 + arm, uB * 1000 + arm)
        # Band-2 vertical extent relative to the shared datum centreline (mm):
        # the section line at perp=0 plus both datum crosses (±arm).
        v_lo = min(0.0, pA * 1000 - arm, pB * 1000 - arm)
        v_hi = max(0.0, pA * 1000 + arm, pB * 1000 + arm)

        vert_layout.append({
            "name": v["name"], "pick_L": pick_L,
            "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
            "cz": v["center_mm"][2], "xs": v["xsize_mm"], "ys": v["ysize_mm"],
            "uA": uA, "pA": pA, "uB": uB, "pB": pB,
            "left_rel": left_rel, "right_rel": right_rel, "v_lo": v_lo, "v_hi": v_hi,
        })

    datum_zero_y = image_zero = z0_x1 = z0_x2 = z0_y = 0.0
    if vert_layout:
        # Band 1 top edge: plans + their datum crosses (Datum B is top-right).
        band1_top = max(all_py_max, p2y + arm)

        # Band 2 centreline: where every section line sits (the section-plane
        # level).  Placed so the lowest datum-cross arm clears band 1 by the gap.
        global_v_lo  = min(e["v_lo"] for e in vert_layout)
        global_v_hi  = max(e["v_hi"] for e in vert_layout)
        datum_zero_y = band1_top + gap_plan - global_v_lo
        band2_top    = datum_zero_y + global_v_hi

        # Band 3 Z=0 level: images grow upward from here, Z0 Level line sits on it.
        global_img_lo = min(0.0, min(e["v_min"] * 1000 for e in vert_layout))
        image_zero    = band2_top + gap_plan - global_img_lo

        # Assign each column a horizontal anchor fp1_x, left-to-right, spaced by
        # the full column extent so neither images nor datum crosses overlap.
        x_cursor = all_px_min
        for e in vert_layout:
            e["fp1_x"] = x_cursor - e["left_rel"]
            x_cursor += (e["right_rel"] - e["left_rel"]) + gap_between

        # Z0 Level line spans all image columns plus a margin.
        img_left  = min(e["fp1_x"] + e["u_min"] * 1000 for e in vert_layout)
        img_right = max(e["fp1_x"] + e["u_max"] * 1000 for e in vert_layout)
        z0_x1 = img_left  - cross_offset
        z0_x2 = img_right + cross_offset
        z0_y  = image_zero

    # ── Emit macro code ───────────────────────────────────────────────────────
    header    = _MACRO_HEADER.replace("{datum_r}", f"{arm:.1f}")
    lines     = [header]
    vert_iter = iter(vert_layout)

    # ── BIM hierarchy: Site > Building > type groups ──────────────────────────
    lines.append("# ── Site > Building")
    lines.append(f"_site = _upsert_site('Site')")
    lines.append(f"_building = _upsert_building({repr(proj_name)})")
    lines.append("_nest(_site, _building)")
    lines.append("")

    # Plans / Facades / Sections groups under the Building; each Level (one per
    # image) is filed under the group matching its type. Only emit folders present.
    _FOLDERS = {
        "plan":    ("FolderPlans",    "Plans",    "_folder_plans"),
        "facade":  ("FolderFacades",  "Facades",  "_folder_facades"),
        "section": ("FolderSections", "Sections", "_folder_sections"),
    }
    present_types = {img["type"] for img in images}
    lines.append("# ── Type groups under the Building (Plans / Facades / Sections)")
    for t in ("plan", "facade", "section"):
        if t in present_types:
            gname, glabel, gvar = _FOLDERS[t]
            lines.append(f"{gvar} = _upsert_group({repr(gname)}, {repr(glabel)})")
            lines.append(f"_nest(_building, {gvar})")
    lines.append("")

    for item in images:
        is_plan = item["type"] == "plan"
        name  = item["name"]
        base  = _ident(name)
        fp    = repr(str(Path(item["filepath"]).resolve()))
        xs    = item["xsize_mm"]
        ys    = item["ysize_mm"]

        img_name  = base + "Image"
        da_name   = base + "DatumA"
        db_name   = base + "DatumB"
        sl_name   = base + "SectionLine"
        img_label = f"{name} Image"
        da_label  = f"{name} Datum A"
        db_label  = f"{name} Datum B"
        sl_label  = f"{name} Section Line"

        lines.append(f"# ── {name}")
        # The Level (BuildingPart) is the per-element container the user draws into.
        lines.append(
            f"_level = _upsert_level({repr(name)}, storey={is_plan})"
        )

        if is_plan:
            cx = item["center_mm"][0]
            cy = item["center_mm"][1]
            lines.append(
                f"_img = _upsert_plane({repr(img_name)}, {repr(img_label)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
            )
            lines.append(
                f"_da = _upsert_datum({repr(da_name)}, {repr(da_label)}, "
                f"{p1x:.3f}, {p1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_db = _upsert_datum({repr(db_name)}, {repr(db_label)}, "
                f"{p2x:.3f}, {p2y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_nest(_level, _img, _da, _db)")

        else:
            e      = next(vert_iter)   # consume this element's layout
            fp1_x  = e["fp1_x"]
            # Band 3: image, anchored at the same fp1_x column as its datums.
            cx = fp1_x + (e["u_min"] + e["u_max"]) / 2 * 1000
            cy = image_zero + e["cz"]   # floor at Z=0 (image_zero), grows up
            lines.append(
                f"_img = _upsert_plane({repr(img_name)}, {repr(img_label)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
            )
            # Band 2: the two datums are the SAME world points as the plan's
            # bbox-corner datums, rigidly transformed into this section's frame
            # (the rigid map lays u_hat -> +X, P1 at perp=0).  |A-B| equals the
            # plan pair AND the rotation encodes the exact angle that levels this
            # section, so a copied plan: Move A->A, Rotate around A B->B, lands
            # aligned.  The section line is the P1->P2 pick laid horizontal along
            # the band-2 centreline (datum_zero_y).
            da_x = fp1_x + e["uA"] * 1000
            da_y = datum_zero_y + e["pA"] * 1000
            db_x = fp1_x + e["uB"] * 1000
            db_y = datum_zero_y + e["pB"] * 1000
            sl_x1 = fp1_x
            sl_x2 = fp1_x + e["pick_L"] * 1000
            lines.append(
                f"_da = _upsert_datum({repr(da_name)}, {repr(da_label)}, "
                f"{da_x:.3f}, {da_y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_db = _upsert_datum({repr(db_name)}, {repr(db_label)}, "
                f"{db_x:.3f}, {db_y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_sl = _upsert_line({repr(sl_name)}, {repr(sl_label)}, "
                f"{sl_x1:.3f}, {datum_zero_y:.3f}, {sl_x2:.3f}, {datum_zero_y:.3f}, "
                f"{_Z_FLAT_MM:.1f}, (0.0, 0.0, 0.0), 3.0)"
            )
            lines.append(f"_nest(_level, _img, _da, _db, _sl)")

        # File this Level under its type group.
        _parent_var = _FOLDERS[item["type"]][2]
        lines.append(f"_nest({_parent_var}, _level)")
        lines.append("")

    # Global Z=0 reference line — filed under the Building (spans all sections).
    if verticals:
        lines.append("# ── Z0 Level: global Z=0 reference line (runs across the image band)")
        lines.append(
            f"_z0 = _upsert_line('Z0Line', 'Z0 Level', "
            f"{z0_x1:.3f}, {z0_y:.3f}, {z0_x2:.3f}, {z0_y:.3f}, "
            f"{_Z_FLAT_MM:.1f})"
        )
        lines.append("_nest(_building, _z0)")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
