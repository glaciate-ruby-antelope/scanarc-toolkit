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
Placed in a horizontal row ABOVE the plans.  Images hang DOWN from the floor
datum (y_zero): floor (Z=0) is at the TOP of the row, ceiling at the bottom.

  - Identity rotation: image width (u) along world X, image height (Z) along
    world Y.
  - All images share the same y_zero, so the same Y coordinate = same
    real-world height across every facade and section.
  - A blue reference line marks y_zero (floor level) across the full row.

Reference crosses
-----------------
p1 / p2  (in every group): combined bounding-box corners of all floor plans.
          Shared registration marks — copying the plan group takes them along.

fp1 / fp2 (in facade/section groups): floor-level (Z=0) positions for P1 and
          P2, placed at y_zero = ABOVE the hanging images.

Workflow — copy plan to compare with a facade:
  1. Select the plan group and copy it (Edit → Duplicate / Ctrl+D).
  2. In FreeCAD Draft: Move + Rotate the copy so its p1/p2 align with the
     facade's fp1/fp2.
  3. The copied plan appears next to the facade, oriented so the correct wall
     side is parallel to the elevation image.
"""

import json
import math
from pathlib import Path


_Z_FLAT_MM       =  -100.0   # Z=-10 cm for all flat images
_CROSS_ARM_MM    =  1000.0   # half-length of each cross arm (100 cm)
_CROSS_OFFSET_MM =   800.0   # outset from plan bbox to cross centre
_GAP_BETWEEN_MM  =  1000.0   # horizontal gap between adjacent facade images
_GAP_PLAN_MM     =  3000.0   # vertical gap: plan top → bottom of facade row


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Layout:
#   Plans: stacked at real-world XY, P1=bottom-left, P2=top-right.
#   Facades/sections: row above plans; images hang DOWN from floor datum (Z=0).
#   p1/p2 = plan bbox corners (shared by all groups).
#   fp1/fp2 = floor-level P1/P2 picks, above each facade/section image.
#
# Workflow:
#   1. All images are flat on the XY plane at Z=-10 cm.  Work in Top view.
#   2. Double-click a group to activate it, then trace with Draft tools.
#   3. Blue line = Z=0 floor datum across the row (above the hanging images).
#   4. To compare plan with a facade: copy plan group, Move+Rotate its p1/p2
#      to align with the facade's fp1/fp2.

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
    "  Blue line  = Z=0 floor datum (top of elevation/section row).\\n"
    "  p1/p2      = plan bbox corners, in every group (shared registration).\\n"
    "  fp1/fp2    = floor-level P1/P2 picks, above each facade/section image.\\n"
    "  Compare plan with a facade:\\n"
    "    Copy plan group → Move+Rotate its p1/p2 onto the facade's fp1/fp2.\\n"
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
        max_v_max_mm = max(v["v_max_m"] * 1000 for v in verticals)
        # Ceiling of tallest facade = y_zero − max_v_max_mm
        # Plan top = all_py_max
        # Place row with _GAP_PLAN_MM gap between plan top and tallest ceiling:
        y_zero = all_py_max + _GAP_PLAN_MM + max_v_max_mm

        # Assign X positions: left-to-right starting from plan left edge
        x_cursor  = all_px_min
        vert_centers: list[tuple[float, float]] = []
        for v in verticals:
            cx = x_cursor + v["xsize_mm"] / 2
            cy = y_zero - v["center_mm"][2]   # images hang down: subtract v_center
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
    header    = _MACRO_HEADER.replace("{arm}", f"{_CROSS_ARM_MM:.1f}")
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
            # Shared P1 / P2 only — no facade-specific picks for plans
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{p1x:.3f}, {p1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{p2x:.3f}, {p2y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2)")

        else:
            cx, cy = next(vert_iter)  # consume next row position
            lines.append(
                f"_img = _upsert_plane({repr(fc)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
                # alpha_deg=0 → width along world X, height along world Y (upright)
            )

            # Shared P1 / P2 (plan bbox corners) — same as every other element
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{p1x:.3f}, {p1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{p2x:.3f}, {p2y:.3f}, {_Z_FLAT_MM:.1f})"
            )

            # fp1/fp2: floor-level picks for P1 and P2, move with the group.
            # Images hang down from y_zero, so these crosses sit ABOVE the image.
            # X positions: P1 and P2 projected onto the row (u=0 and u=pick_L).
            # Y position: y_zero (the Z=0 floor datum line).
            # Use these as alignment handles when copying the plan to this element.
            p1_xy   = item["p1_xy"]
            p2_xy   = item["p2_xy"]
            pick_L  = math.sqrt((p2_xy[0]-p1_xy[0])**2 + (p2_xy[1]-p1_xy[1])**2)
            u_min_m = item["u_min_m"]
            x_left  = cx - xs / 2
            fp1_x   = x_left + (-u_min_m)          * 1000
            fp2_x   = x_left + (pick_L - u_min_m)  * 1000
            lines.append(
                f"_fp1 = _upsert_cross({repr(fc + '_fp1')}, "
                f"{fp1_x:.3f}, {y_zero:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_fp2 = _upsert_cross({repr(fc + '_fp2')}, "
                f"{fp2_x:.3f}, {y_zero:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2, _fp1, _fp2)")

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
