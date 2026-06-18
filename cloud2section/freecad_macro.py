"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images
as Image::ImagePlane objects in a flat 2D drafting layout at Z=-10cm.

All images are placed on the XY plane (top working plane) at Z=-100mm.

Floor plans
-----------
Placed at their real-world XY centre (same footprint as the cloud coordinate
system).  Multiple plans at different elevations are stacked on top of each
other (toggle visibility to switch between floors).

Facades and sections — vertical row layout
------------------------------------------
Placed in a horizontal row ABOVE the plans, with floor (Z=0) at the bottom
and ceiling at the top.  All images share the same y_zero so the same Y
coordinate represents the same real-world height on every image.
A blue reference line marks y_zero (floor level) across the full row.

Datum-pair system
-----------------
Every image group contains exactly two datum objects:

  datum A  — black "+"  with a snappable centre vertex
  datum B  — black "×"  with a snappable centre vertex

For facade/section groups:
  A and B are placed above the image top (+ _DATUM_CLEARANCE_MM), at the
  row X positions of the section-line endpoints P1 and P2.

For plan groups:
  A and B are placed at the section-line endpoints P1 and P2 in world XY
  (one datum pair per facade/section inside the plan group).

Workflow — align a plan copy to a facade/section (e.g. "nord"):
  1. Select the plan group → Duplicate (Ctrl+D in FreeCAD).
  2. Draft Move: snap plan-copy datum "nord A" onto the nord group's datum A.
  3. Draft Rotate around that point: snap plan-copy datum "nord B" onto nord B.
  4. The plan copy is correctly oriented next to the facade.
"""

import json
import math
from pathlib import Path


_Z_FLAT_MM            =  -100.0   # Z=-10 cm for all flat images
_CROSS_ARM_MM         =  1000.0   # half-length of each cross arm (100 cm)
_CROSS_OFFSET_MM      =   800.0   # outset from plan bbox to cross centre
_GAP_BETWEEN_MM       =  1000.0   # horizontal gap between adjacent facade images
_GAP_PLAN_MM          =  3000.0   # vertical gap: plan top → bottom of facade row
_DATUM_ARM_MM         =   500.0   # half-arm of datum marker lines
_DATUM_CLEARANCE_MM   =   800.0   # gap above image top to target datum centre


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Layout:
#   Plans: stacked at real-world XY.
#   Facades/sections: row above plans; floor (Z=0) at bottom, ceiling at top.
#   p1/p2 = shared plan-bbox registration crosses (all groups).
#   Each group has two black datums: A (+) and B (×), snappable centre vertex.
#     Plan groups: one A+B pair per facade/section, at section-line world XY.
#     Facade/section groups: A+B above the image at the section-line row X.
#
# Workflow — align plan copy to a facade:
#   1. Copy the plan group (Ctrl+D).
#   2. Draft Move: snap plan "FW A" onto FW group's datum A.
#   3. Draft Rotate: snap plan "FW B" onto FW group's datum B.
#   4. Plan copy is correctly oriented next to the facade.

import os
import Part
import FreeCAD
import FreeCADGui

doc = FreeCAD.activeDocument()
if doc is None:
    doc = FreeCAD.newDocument("Sections")


def _upsert_group(name, label):
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("App::DocumentObjectGroup", name)
    obj.Label = label
    return obj


def _upsert_plane(name, filepath, cx_mm, cy_mm, cz_mm,
                  xsize_mm, ysize_mm, alpha_deg=0.0):
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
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


def _upsert_cross(name, cx_mm, cy_mm, cz_mm, arm_mm={arm}):
    """Orange cross (+) marker."""
    e1 = Part.makeLine(
        FreeCAD.Vector(cx_mm - arm_mm, cy_mm, cz_mm),
        FreeCAD.Vector(cx_mm + arm_mm, cy_mm, cz_mm))
    e2 = Part.makeLine(
        FreeCAD.Vector(cx_mm, cy_mm - arm_mm, cz_mm),
        FreeCAD.Vector(cx_mm, cy_mm + arm_mm, cz_mm))
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.Compound([e1, e2])
    obj.Label = name
    try:
        obj.ViewObject.LineColor  = (0.0, 0.0, 0.0)
        obj.ViewObject.LineWidth  = 2.0
        obj.ViewObject.PointColor = (0.0, 0.0, 0.0)
        obj.ViewObject.PointSize  = 4.0
    except Exception:
        pass
    return obj


def _upsert_line(name, x1, y1, x2, y2, cz_mm, color=(0.2, 0.4, 0.8), width=2.0):
    """Coloured line between two XY positions."""
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeLine(
        FreeCAD.Vector(x1, y1, cz_mm),
        FreeCAD.Vector(x2, y2, cz_mm))
    obj.Label = name
    try:
        obj.ViewObject.LineColor = color
        obj.ViewObject.LineWidth = width
    except Exception:
        pass
    return obj


def _upsert_datum_a(name, label, cx_mm, cy_mm, cz_mm, arm_mm={datum_arm}):
    """Black '+' datum — centre IS a vertex (snappable). Point A."""
    c = FreeCAD.Vector(cx_mm, cy_mm, cz_mm)
    edges = [
        Part.makeLine(FreeCAD.Vector(cx_mm - arm_mm, cy_mm, cz_mm), c),
        Part.makeLine(c, FreeCAD.Vector(cx_mm + arm_mm, cy_mm, cz_mm)),
        Part.makeLine(FreeCAD.Vector(cx_mm, cy_mm - arm_mm, cz_mm), c),
        Part.makeLine(c, FreeCAD.Vector(cx_mm, cy_mm + arm_mm, cz_mm)),
    ]
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.Compound(edges)
    obj.Label = label
    try:
        obj.ViewObject.LineColor = (0.0, 0.0, 0.0)
        obj.ViewObject.LineWidth = 3.0
    except Exception:
        pass
    return obj


def _upsert_datum_b(name, label, cx_mm, cy_mm, cz_mm, arm_mm={datum_arm}):
    """Black '×' datum — centre IS a vertex (snappable). Point B."""
    a = arm_mm * 0.7071
    c = FreeCAD.Vector(cx_mm, cy_mm, cz_mm)
    edges = [
        Part.makeLine(FreeCAD.Vector(cx_mm - a, cy_mm - a, cz_mm), c),
        Part.makeLine(c, FreeCAD.Vector(cx_mm + a, cy_mm + a, cz_mm)),
        Part.makeLine(FreeCAD.Vector(cx_mm + a, cy_mm - a, cz_mm), c),
        Part.makeLine(c, FreeCAD.Vector(cx_mm - a, cy_mm + a, cz_mm)),
    ]
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.Compound(edges)
    obj.Label = label
    try:
        obj.ViewObject.LineColor = (0.0, 0.0, 0.0)
        obj.ViewObject.LineWidth = 3.0
    except Exception:
        pass
    return obj


def _add_to_group(group, *objs):
    for obj in objs:
        if obj is not None and obj not in group.Group:
            group.addObject(obj)

'''

_MACRO_FOOTER = '''\

doc.recompute()
try:
    FreeCADGui.activeDocument().activeView().viewTop()
    FreeCADGui.SendMsgToActiveView("ViewFit")
except Exception:
    pass
FreeCAD.Console.PrintMessage(
    "[cloud2section] Done — {n} section(s) loaded.\\n"
    "  Blue line = Z=0 floor level across the elevation/section row.\\n"
    "  Datums (black + and ×, snappable centre):\\n"
    "    Plan groups:          one A+B pair per facade, at section-line world XY.\\n"
    "    Facade/section groups: A+B above image at section-line row position.\\n"
    "  Align: copy plan group → Move A→A → Rotate B→B.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images    = meta["images"]
    plans     = [img for img in images if img["type"] == "plan"]
    verticals = [img for img in images if img["type"] in ("facade", "section")]

    # ── Combined bounding box of all floor plans ──────────────────────────────
    # P1 (bottom-left) and P2 (top-right) are shared by ALL element groups.
    if plans:
        all_px_min = min(p["center_mm"][0] - p["xsize_mm"] / 2 for p in plans)
        all_px_max = max(p["center_mm"][0] + p["xsize_mm"] / 2 for p in plans)
        all_py_min = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        all_py_max = max(p["center_mm"][1] + p["ysize_mm"] / 2 for p in plans)
    else:
        # No plans: place crosses at a fallback position
        all_px_min = all_px_max = all_py_min = all_py_max = 0.0

    # Shared cross positions for every group
    p1x = all_px_min - _CROSS_OFFSET_MM   # bottom-left
    p1y = all_py_min - _CROSS_OFFSET_MM
    p2x = all_px_max + _CROSS_OFFSET_MM   # top-right
    p2y = all_py_max + _CROSS_OFFSET_MM

    # ── Vertical row layout for facades / sections ────────────────────────────
    # Images hang DOWN from y_zero: floor (Z=0) is at the top, ceiling at bottom.
    # This puts fp1/fp2 (floor datum crosses) visually above each image, and the
    # ceiling of facades is adjacent to the plan area below.
    # y_zero = Y coordinate in the flat layout that corresponds to Z=0 in the cloud.
    # All images share the same y_zero → the same Y is the same real-world height
    # on every facade and section.
    if verticals:
        # Floor-at-bottom layout: floor (Z=0) is at the bottom of the row.
        # y_zero is the Y in flat layout that corresponds to Z=0 in the cloud.
        # Images grow upward: cy = y_zero + center_mm[2].
        # The row bottom = y_zero + min(center_mm[2] - ysize_mm/2).
        # We place the row so its bottom edge sits _GAP_PLAN_MM above all_py_max.
        min_v_bot_mm = min(v["center_mm"][2] - v["ysize_mm"] / 2 for v in verticals)
        y_zero = all_py_max + _GAP_PLAN_MM - min_v_bot_mm

        # Assign X positions: left-to-right starting from plan left edge
        x_cursor  = all_px_min
        vert_centers: list[tuple[float, float]] = []
        for v in verticals:
            cx = x_cursor + v["xsize_mm"] / 2
            cy = y_zero + v["center_mm"][2]   # floor at bottom: add v_center
            vert_centers.append((cx, cy))
            x_cursor += v["xsize_mm"] + _GAP_BETWEEN_MM

        # Z=0 reference line spans the full row width plus some margin
        row_right_mm = x_cursor - _GAP_BETWEEN_MM   # right edge of last image
        z0_x1 = min(p1x, all_px_min - _CROSS_OFFSET_MM)
        z0_x2 = max(p2x, row_right_mm + _CROSS_OFFSET_MM)
        z0_y  = y_zero
    else:
        vert_centers = []
        z0_x1 = z0_x2 = z0_y = 0.0

    # ── Emit macro code ───────────────────────────────────────────────────────
    header    = (_MACRO_HEADER
                 .replace("{arm}",      f"{_CROSS_ARM_MM:.1f}")
                 .replace("{datum_arm}", f"{_DATUM_ARM_MM:.1f}"))
    lines     = [header]
    vert_iter = iter(vert_centers)

    for item in images:
        is_plan = item["type"] == "plan"
        fc    = item["fc_name"]
        name  = item["name"]
        fp    = repr(str(Path(item["filepath"]).resolve()))
        xs    = item["xsize_mm"]
        ys    = item["ysize_mm"]
        label = f"{item['type'].capitalize()}: {name}"

        lines.append(f"# ── {item['type'].upper()}: {name}")
        lines.append(f"_grp = _upsert_group({repr(fc + '_grp')}, {repr(label)})")

        if is_plan:
            cx = item["center_mm"][0]
            cy = item["center_mm"][1]
            lines.append(
                f"_img = _upsert_plane({repr(fc)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
            )
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{p1x:.3f}, {p1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{p2x:.3f}, {p2y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2)")
            # One datum pair per facade/section — at section-line world XY.
            # Copy this plan group; snap "FW A/B" to the FW facade's A/B.
            for v in verticals:
                vfc   = v["fc_name"]
                vname = v["name"].replace("'", "")
                p1xw  = v["p1_xy"][0] * 1000
                p1yw  = v["p1_xy"][1] * 1000
                p2xw  = v["p2_xy"][0] * 1000
                p2yw  = v["p2_xy"][1] * 1000
                lines.append(
                    f"_da = _upsert_datum_a({repr(fc + '_' + vfc + '_da')}, "
                    f"{repr(vname + ' A')}, {p1xw:.3f}, {p1yw:.3f}, {_Z_FLAT_MM:.1f})"
                )
                lines.append(
                    f"_db = _upsert_datum_b({repr(fc + '_' + vfc + '_db')}, "
                    f"{repr(vname + ' B')}, {p2xw:.3f}, {p2yw:.3f}, {_Z_FLAT_MM:.1f})"
                )
                lines.append("_add_to_group(_grp, _da, _db)")

        else:
            cx, cy = next(vert_iter)  # consume next row position
            lines.append(
                f"_img = _upsert_plane({repr(fc)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
            )
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{p1x:.3f}, {p1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{p2x:.3f}, {p2y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            # Two datums above the image at the section-line row X positions.
            p1_xy   = item["p1_xy"]
            p2_xy   = item["p2_xy"]
            pick_L  = math.sqrt((p2_xy[0]-p1_xy[0])**2 + (p2_xy[1]-p1_xy[1])**2)
            u_min_m = item["u_min_m"]
            x_left  = cx - xs / 2
            fp1_x   = x_left + (-u_min_m) * 1000
            fp2_x   = x_left + (pick_L - u_min_m) * 1000
            target_y = y_zero + item["v_max_m"] * 1000 + _DATUM_CLEARANCE_MM
            lines.append(
                f"_da = _upsert_datum_a({repr(fc + '_da')}, 'A', "
                f"{fp1_x:.3f}, {target_y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_db = _upsert_datum_b({repr(fc + '_db')}, 'B', "
                f"{fp2_x:.3f}, {target_y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2, _da, _db)")

        lines.append("")

    # Global Z=0 reference line (not in any group — stays fixed as global datum)
    if verticals:
        lines.append("# ── Z=0 global floor-level reference line")
        lines.append(
            f"_upsert_line('c2s__z0', "
            f"{z0_x1:.3f}, {z0_y:.3f}, {z0_x2:.3f}, {z0_y:.3f}, "
            f"{_Z_FLAT_MM:.1f})"
        )
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
