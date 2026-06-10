"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images
as Image::ImagePlane objects in a flat 2D drafting layout at Z=-10cm.

All images are placed on the XY plane (top working plane) at Z=-100mm.

Floor plans: at their real-world XY centre, stacked (toggle visibility).

Facades / sections — initial "unfolded" position:
  Each facade/section is placed adjacent to its wall on the floor plan, as if
  the vertical plane was "folded down" outward (in the n_hat direction) around
  the floor-level pick line (P1–P2).  The image is correctly rotated to match
  the wall angle for any section orientation.

  Reference crosses P1/P2 sit at the world P1/P2 positions (on the wall line
  at floor level Z=0) so the user can move a facade group to a staging row and
  later fold it back by snapping the crosses to those same positions on the plan.

  A floor-level line (Z=0) is added to each facade/section group, tracing the
  wall segment in the plan.
"""

import json
import math
from pathlib import Path


_Z_FLAT_MM       =  -100.0   # Z=-10 cm for all flat images
_CROSS_ARM_MM    =  1000.0   # half-length of each cross arm (100 cm)
_CROSS_OFFSET_MM =   800.0   # extra gap from plan image edge to plan-group cross


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Workflow:
#   All images are flat on the XY plane at Z=-10 cm.  Work in Top view.
#
#   Facades and sections start in their "unfolded" position — adjacent to
#   their wall on the floor plan, rotated at the correct angle.
#   P1/P2 orange crosses sit on the wall line at floor level.
#
#   To move a facade to a staging row:  select the group and translate it.
#   To fold it back:  snap its P1 cross to the P1 position on the plan and
#     its P2 cross to P2 — FreeCAD will rotate and translate into place.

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
        obj.ViewObject.Transparency = 20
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
        obj.ViewObject.LineColor  = (1.0, 0.55, 0.0)
        obj.ViewObject.LineWidth  = 2.0
        obj.ViewObject.PointColor = (1.0, 0.55, 0.0)
        obj.ViewObject.PointSize  = 4.0
    except Exception:
        pass
    return obj


def _upsert_line(name, x1, y1, x2, y2, cz_mm, color=(0.2, 0.4, 0.8), width=1.5):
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
    "  Facades/sections are in their initial unfolded position.\\n"
    "  Snap P1/P2 crosses to plan positions to fold elements back.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images = meta["images"]
    plans  = [img for img in images if img["type"] == "plan"]

    # Combined bounding box for plan crosses → all plan groups share the same
    # cross positions so they overlap perfectly when stacked
    if plans:
        all_px_min = min(p["center_mm"][0] - p["xsize_mm"] / 2 for p in plans)
        all_px_max = max(p["center_mm"][0] + p["xsize_mm"] / 2 for p in plans)
        all_py_min = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        all_py_max = max(p["center_mm"][1] + p["ysize_mm"] / 2 for p in plans)
        plan_bl = (all_px_min - _CROSS_OFFSET_MM, all_py_min - _CROSS_OFFSET_MM)
        plan_tr = (all_px_max + _CROSS_OFFSET_MM, all_py_max + _CROSS_OFFSET_MM)
    else:
        plan_bl = plan_tr = (0.0, 0.0)

    header = _MACRO_HEADER.replace("{arm}", f"{_CROSS_ARM_MM:.1f}")
    lines  = [header]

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
            # Plans: real-world XY centre, identity rotation
            cx    = item["center_mm"][0]
            cy    = item["center_mm"][1]
            alpha = 0.0
            lines.append(
                f"_img = _upsert_plane({repr(fc)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f})"
            )
            # Crosses: combined BL and TR → identical for all plans
            c1x, c1y = plan_bl
            c2x, c2y = plan_tr
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{c1x:.3f}, {c1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{c2x:.3f}, {c2y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2)")

        else:
            # Facades/sections: "unfolded from roof" initial position
            #
            # Rotation by alpha_deg maps:  local +X → u_hat,  local +Y → −n_hat.
            # So the image TOP (z_max rows = roof) ends up on the −n_hat side = the
            # building wall side, adjacent to the floor plan.
            # The image BOTTOM (z_min rows) extends outward in the n_hat direction.
            #
            # Center = p1 + u_center * u_hat + (ys_m/2) * n_hat
            #   • image top  (−n_hat side): p1 + u_center * u_hat + 0      ← at wall
            #   • image bottom (+n_hat side): p1 + u_center * u_hat + ys_m  ← outward
            #
            # P1/P2 orange crosses: at world P1/P2 positions = on the wall boundary
            # in the floor plan, matching the hinge line.  Snap these back to fold
            # the facade group into its correct position.
            #
            # Z=0 reference line: horizontal line at floor level (v=0).
            # Distance from hinge = v_max_m (in the n_hat direction), so the line
            # appears between the image top (roof hinge) and image bottom (scan min).
            #
            p1   = item["p1_xy"]      # [x1, y1] world metres
            p2   = item["p2_xy"]
            dx   = p2[0] - p1[0]
            dy   = p2[1] - p1[1]
            L    = math.sqrt(dx * dx + dy * dy)
            ux, uy = dx / L, dy / L            # u_hat (along wall, P1→P2)
            nx, ny = uy, -ux                   # n_hat = cross(u_hat, Z) (outward)

            p1xmm = p1[0] * 1000
            p1ymm = p1[1] * 1000

            # Image centre: (ys_m/2) outward from the roof-level hinge
            ys_m = item["ysize_mm"] / 1000.0
            cx   = item["center_mm"][0] + (ys_m / 2) * 1000 * nx
            cy   = item["center_mm"][1] + (ys_m / 2) * 1000 * ny

            alpha = item["alpha_deg"]

            lines.append(
                f"_img = _upsert_plane({repr(fc)}, {fp}, "
                f"{cx:.3f}, {cy:.3f}, {_Z_FLAT_MM:.1f}, "
                f"{xs:.3f}, {ys:.3f}, {alpha:.4f})"
            )

            # P1 and P2 crosses at world P1/P2 positions (on wall / hinge line)
            c1x, c1y = p1xmm, p1ymm
            c2x, c2y = p2[0] * 1000, p2[1] * 1000
            lines.append(
                f"_c1 = _upsert_cross({repr(fc + '_p1')}, "
                f"{c1x:.3f}, {c1y:.3f}, {_Z_FLAT_MM:.1f})"
            )
            lines.append(
                f"_c2 = _upsert_cross({repr(fc + '_p2')}, "
                f"{c2x:.3f}, {c2y:.3f}, {_Z_FLAT_MM:.1f})"
            )

            # Z=0 line at floor level (v=0): distance v_max_m outward from hinge
            v_max_m = item["v_max_m"]
            z0x1 = p1xmm + item["u_min_m"] * 1000 * ux + v_max_m * 1000 * nx
            z0y1 = p1ymm + item["u_min_m"] * 1000 * uy + v_max_m * 1000 * ny
            z0x2 = p1xmm + item["u_max_m"] * 1000 * ux + v_max_m * 1000 * nx
            z0y2 = p1ymm + item["u_max_m"] * 1000 * uy + v_max_m * 1000 * ny
            lines.append(
                f"_z0 = _upsert_line({repr(fc + '_z0')}, "
                f"{z0x1:.3f}, {z0y1:.3f}, {z0x2:.3f}, {z0y2:.3f}, "
                f"{_Z_FLAT_MM:.1f})"
            )
            lines.append(f"_add_to_group(_grp, _img, _c1, _c2, _z0)")

        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
