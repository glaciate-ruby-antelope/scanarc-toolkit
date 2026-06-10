"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images
as Image::ImagePlane objects in a flat 2D drafting layout at Z=-10cm.

All images are placed on the XY plane (top working plane) at Z=-100mm:
  - Floor plans:        at their real-world XY centre, stacked (user toggles visibility)
  - Facades/sections:   laid out in a row below the plans, bottom-aligned so
                        that the Y coordinate in the flat layout corresponds to
                        real-world height (Z); horizontal lines drawn at the same
                        Y value are at the same elevation across all facades.

Each element gets:
  - Image::ImagePlane   (flat, no rotation)
  - Two Part::Feature crosses (P1 and P2 reference marks):
      Plans:           to the left and right of the image, vertically centred
      Facades/sections: above the top edge of the image, at the left and right ends

Re-running the macro updates existing objects in place; new sections are added.
Objects removed from TOML must be deleted manually.
"""

import json
from pathlib import Path


# ── layout constants (mm) ────────────────────────────────────────────────────
_Z_FLAT_MM         =  -100.0   # Z=-10cm for all flat images
_CROSS_ARM_MM      =   150.0   # half-length of each cross arm
_CROSS_OFFSET_MM   =   400.0   # gap from image edge to cross centre
_GAP_BETWEEN_MM    =  1000.0   # gap between adjacent facade/section images
_GAP_BELOW_PLAN_MM = 3000.0   # gap between plan bottom and facade top


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Workflow:
#   All images are flat on the XY plane at Z=-10cm.
#   Work in Top view (numpad 2 or View > Standard Views > Top).
#   Floor plans are at their real-world XY position; facades/sections are in a
#   row below them. Heights align: the same Y position on any facade or section
#   represents the same real-world elevation.
#
#   Reference crosses (P1/P2) mark the left and right ends of each facade.
#   To align a facade back to its position on the floor plan, move the group
#   so that its crosses match the corresponding wall on the plan image.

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
    """Cross (+) marker at the given position."""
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
        obj.ViewObject.LineColor = (1.0, 0.55, 0.0)   # orange
        obj.ViewObject.LineWidth = 2.0
        obj.ViewObject.PointColor = (1.0, 0.55, 0.0)
        obj.ViewObject.PointSize  = 4.0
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
    "  All images are flat on the XY plane at Z=-10cm. Work in Top view.\\n"
    "  Heights align: same Y position = same real-world elevation.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images = meta["images"]
    plans    = [img for img in images if img["type"] == "plan"]
    verticals = [img for img in images if img["type"] in ("facade", "section")]

    # ── compute flat layout positions ────────────────────────────────────────

    # Plans: keep real-world XY, move to Z_FLAT
    plan_flat = {}   # name → (cx_mm, cy_mm)
    for p in plans:
        plan_flat[p["name"]] = (p["center_mm"][0], p["center_mm"][1])

    # Y position of the bottom edge of all plan images (in plan real-world Y)
    if plans:
        y_plan_bottom = min(
            p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans
        )
        x_plan_center = sum(p["center_mm"][0] for p in plans) / len(plans)
    else:
        y_plan_bottom = 0.0
        x_plan_center = 0.0

    # Facades: Y from real-world Z (height), shifted below plans
    # y_offset applied so top of tallest facade is GAP_BELOW_PLAN below plans
    if verticals:
        z_top_max = max(
            v["center_mm"][2] + v["ysize_mm"] / 2 for v in verticals
        )
        y_offset = y_plan_bottom - _GAP_BELOW_PLAN_MM - z_top_max
    else:
        y_offset = 0.0

    # Centre the facade row under the plan centroid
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

    # ── generate macro lines ─────────────────────────────────────────────────

    # Bake the cross arm size into the helper definition
    header = _MACRO_HEADER.replace("{arm}", f"{_CROSS_ARM_MM:.1f}")
    lines = [header]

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
            f"_img = _upsert_plane("
            f"{repr(fc)}, {fp}, "
            f"{cx:.3f}, {cy:.3f}, {cz:.1f}, "
            f"{xs:.3f}, {ys:.3f})"
        )

        if is_plan:
            # Crosses to the left and right of the plan image, vertically centred
            c1x = cx - xs / 2 - _CROSS_OFFSET_MM
            c2x = cx + xs / 2 + _CROSS_OFFSET_MM
            c1y = c2y = cy
        else:
            # Crosses above the top edge, at the left and right ends
            c1x = cx - xs / 2
            c2x = cx + xs / 2
            c1y = c2y = cy + ys / 2 + _CROSS_OFFSET_MM

        lines.append(
            f"_c1 = _upsert_cross("
            f"{repr(fc + '_p1')}, {c1x:.3f}, {c1y:.3f}, {cz:.1f})"
        )
        lines.append(
            f"_c2 = _upsert_cross("
            f"{repr(fc + '_p2')}, {c2x:.3f}, {c2y:.3f}, {cz:.1f})"
        )
        lines.append(f"_add_to_group(_grp, _img, _c1, _c2)")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
