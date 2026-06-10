"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images
as Image::ImagePlane objects in a flat 2D drafting layout at Z=-10cm.

All images are placed on the XY plane (top working plane) at Z=-100mm.

Floor plans: at their real-world XY centre (same footprint as the cloud
  coordinate system). Multiple plans are stacked (same XY, toggle visibility).

Facades and sections: laid out in a row below the plans. The V axis (height)
  maps to Y so heights align across all verticals. Any orientation of the
  original section plane is supported.

Each element group contains:
  - Image::ImagePlane (flat, no rotation)
  - Two orange Part::Feature crosses:
      Plans:            BL and TR corners of the image extent (outside image)
      Facades/sections: P1 and P2 crosses above the top edge at the pick
                        positions — snap these to the P1/P2 positions on the
                        floor plan to fold the element back into position.

A Z=0 reference line spans the full facade/section row.
"""

import json
import math
from pathlib import Path


# ── layout constants (mm) ────────────────────────────────────────────────────
_Z_FLAT_MM         =  -100.0   # Z=-10cm for all flat images
_CROSS_ARM_MM      =  1000.0   # half-length of each cross arm (100cm)
_CROSS_OFFSET_MM   =   800.0   # gap from image edge to cross centre
_GAP_BETWEEN_MM    =  1000.0   # gap between adjacent facade/section images
_GAP_BELOW_PLAN_MM = 3000.0   # gap between plan bottom edge and facade top edge


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Workflow:
#   All images are flat on the XY plane at Z=-10cm.
#   Work in Top view (View > Standard Views > Top).
#
#   Floor plans are at their real-world XY.
#   Facades and sections are in a row below: same Y = same real-world elevation.
#
#   Reference crosses P1/P2 (orange) mark the original pick positions.
#   To fold a facade/section back to its wall position on the floor plan:
#     snap P1 cross → P1 world position, P2 cross → P2 world position.
#   The image will rotate and translate into the correct position.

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


def _upsert_plane(name, filepath, cx_mm, cy_mm, cz_mm, xsize_mm, ysize_mm):
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
    obj.ImageFile = filepath
    obj.XSize     = xsize_mm
    obj.YSize     = ysize_mm
    obj.Placement = FreeCAD.Placement(
        FreeCAD.Vector(cx_mm, cy_mm, cz_mm), FreeCAD.Rotation())
    try:
        obj.ViewObject.Transparency = 20
        obj.ViewObject.Selectable   = False
    except Exception:
        pass
    return obj


def _upsert_cross(name, cx_mm, cy_mm, cz_mm, arm_mm={arm}):
    """Orange cross (+) marker at the given position."""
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
        obj.ViewObject.LineColor  = (1.0, 0.55, 0.0)
        obj.ViewObject.LineWidth  = 2.0
        obj.ViewObject.PointColor = (1.0, 0.55, 0.0)
        obj.ViewObject.PointSize  = 4.0
    except Exception:
        pass
    return obj


def _upsert_line(name, x1, y1, x2, y2, cz_mm, color=(0.2, 0.2, 0.8)):
    """Thin coloured horizontal line between two XY positions."""
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeLine(
        FreeCAD.Vector(x1, y1, cz_mm),
        FreeCAD.Vector(x2, y2, cz_mm))
    obj.Label = name
    try:
        obj.ViewObject.LineColor = color
        obj.ViewObject.LineWidth = 1.0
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
    "  All images flat on XY plane at Z=-10cm. Work in Top view.\\n"
    "  Snap P1/P2 crosses to plan positions to fold elements back into place.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images    = meta["images"]
    plans     = [img for img in images if img["type"] == "plan"]
    verticals = [img for img in images if img["type"] in ("facade", "section")]

    # ── flat layout positions ────────────────────────────────────────────────

    # Plans: keep real-world XY, all at Z_FLAT
    plan_flat = {p["name"]: (p["center_mm"][0], p["center_mm"][1]) for p in plans}

    if plans:
        y_plan_bottom = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        x_plan_center = sum(p["center_mm"][0] for p in plans) / len(plans)
    else:
        y_plan_bottom = 0.0
        x_plan_center = 0.0

    # Verticals: Y from real-world Z (mm), shifted below plans
    if verticals:
        z_top_max = max(v["center_mm"][2] + v["ysize_mm"] / 2 for v in verticals)
        y_offset = y_plan_bottom - _GAP_BELOW_PLAN_MM - z_top_max
    else:
        y_offset = 0.0

    # Centre the row under the plan centroid
    total_w = (
        sum(v["xsize_mm"] for v in verticals)
        + _GAP_BETWEEN_MM * max(0, len(verticals) - 1)
    )
    x_start = x_plan_center - total_w / 2

    vertical_flat = {}   # name → (cx_mm, cy_mm)
    x_cur = x_start
    for v in verticals:
        cx = x_cur + v["xsize_mm"] / 2
        cy = v["center_mm"][2] + y_offset   # real Z → flat Y (height-aligned)
        vertical_flat[v["name"]] = (cx, cy)
        x_cur += v["xsize_mm"] + _GAP_BETWEEN_MM

    # Combined bounding box for all plans → shared cross positions so they overlap
    if plans:
        all_px_min = min(p["center_mm"][0] - p["xsize_mm"] / 2 for p in plans)
        all_px_max = max(p["center_mm"][0] + p["xsize_mm"] / 2 for p in plans)
        all_py_min = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        all_py_max = max(p["center_mm"][1] + p["ysize_mm"] / 2 for p in plans)
        plan_bl = (all_px_min - _CROSS_OFFSET_MM, all_py_min - _CROSS_OFFSET_MM)
        plan_tr = (all_px_max + _CROSS_OFFSET_MM, all_py_max + _CROSS_OFFSET_MM)
    else:
        plan_bl = plan_tr = (0.0, 0.0)

    # ── generate macro body ──────────────────────────────────────────────────

    header = _MACRO_HEADER.replace("{arm}", f"{_CROSS_ARM_MM:.1f}")
    lines  = [header]

    for item in images:
        is_plan = item["type"] == "plan"
        fc   = item["fc_name"]
        name = item["name"]
        fp   = repr(str(Path(item["filepath"]).resolve()))
        xs   = item["xsize_mm"]
        ys   = item["ysize_mm"]
        label = f"{item['type'].capitalize()}: {name}"

        if is_plan:
            cx, cy = plan_flat[name]
        else:
            cx, cy = vertical_flat[name]
        cz = _Z_FLAT_MM

        lines.append(f"# ── {item['type'].upper()}: {name}")
        lines.append(f"_grp = _upsert_group({repr(fc + '_grp')}, {repr(label)})")
        lines.append(
            f"_img = _upsert_plane({repr(fc)}, {fp}, "
            f"{cx:.3f}, {cy:.3f}, {cz:.1f}, {xs:.3f}, {ys:.3f})"
        )

        if is_plan:
            # All plans share the same combined BL/TR → crosses overlap when stacked
            c1x, c1y = plan_bl
            c2x, c2y = plan_tr
        else:
            # P1 and P2 crosses above the top edge at the actual pick positions.
            # flat_x = cx + (u_world - center_u) * 1000
            # P1 is at u=0 (origin = P1), P2 is at u=facade_length.
            center_u_m = (item["u_min_m"] + item["u_max_m"]) / 2
            p1, p2 = item["p1_xy"], item["p2_xy"]
            facade_length_m = math.sqrt(
                (p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2
            )
            c1x = cx + (0 - center_u_m) * 1000           # P1 end
            c2x = cx + (facade_length_m - center_u_m) * 1000  # P2 end
            c1y = c2y = cy + ys / 2 + _CROSS_OFFSET_MM   # above top edge

        lines.append(
            f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
            f"{c1x:.3f}, {c1y:.3f}, {cz:.1f})"
        )
        lines.append(
            f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
            f"{c2x:.3f}, {c2y:.3f}, {cz:.1f})"
        )
        lines.append(f"_add_to_group(_grp, _img, _c1, _c2)")
        lines.append("")

    # Z=0 reference line across the full facade/section row
    if verticals:
        z0_y   = y_offset   # flat Y that corresponds to real-world Z=0
        line_x1 = x_start - _GAP_BETWEEN_MM
        line_x2 = x_start + total_w + _GAP_BETWEEN_MM
        lines.append("# ── Z=0 reference line")
        lines.append(
            f"_upsert_line('c2s_z0_line', {line_x1:.3f}, {z0_y:.3f}, "
            f"{line_x2:.3f}, {z0_y:.3f}, {_Z_FLAT_MM:.1f})"
        )
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
