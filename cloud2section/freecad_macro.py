"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images
as Image::ImagePlane objects at their correct 3D positions, with
Draft::WorkingPlaneProxy objects for one-click working-plane + camera alignment.

Re-running the macro after adding sections updates existing objects in place;
existing traced geometry is not affected.

Image plane orientation
-----------------------
- Vertical (facades/sections): rot_z(alpha) · rot_x(90°)
  Local X = u_hat (along facade), local Y = world Z (up), local Z = outward normal.
- Horizontal (plans): identity rotation. Local X = world X, local Y = world Y.

Working plane proxy
-------------------
- Placement matches the image plane orientation so double-clicking sets the Draft
  working plane to the facade / plan surface.
- ViewData stores a pre-computed orthographic camera view so the viewport snaps
  perpendicular to the section on double-click.
"""

import json
from pathlib import Path


_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Workflow (Draft workbench):
#   1. Double-click a proxy (c2s_<name>_wp) → sets Draft WP + snaps camera
#   2. Double-click the group folder → activates it (shown bold)
#   3. Draw — geometry lands in the group on the working plane
#   4. Double-click the document root when done

import math
import os
import FreeCAD
import FreeCADGui
try:
    import Draft
except Exception:
    pass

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
                  xsize_mm, ysize_mm, alpha_deg, is_vertical):
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
    obj.ImageFile = filepath
    obj.XSize     = xsize_mm
    obj.YSize     = ysize_mm
    if is_vertical:
        rot = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), alpha_deg).multiply(
              FreeCAD.Rotation(FreeCAD.Vector(1, 0, 0), 90))
    else:
        rot = FreeCAD.Rotation()
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(cx_mm, cy_mm, cz_mm), rot)
    try:
        obj.ViewObject.Transparency = 20
        obj.ViewObject.Selectable   = False
    except Exception:
        pass
    return obj


def _upsert_wp_proxy(name, placement, view_data, display_size_mm=1000):
    """Create or update a Draft::WorkingPlaneProxy.
    Placement defines the working plane; ViewData is the saved camera view."""
    obj = doc.getObject(name)
    if obj is None:
        try:
            from draftobjects.wpproxy import WorkingPlaneProxy as _WPC
            obj = doc.addObject("App::FeaturePython", name)
            _WPC(obj)
            if FreeCAD.GuiUp:
                from draftviewproviders.view_wpproxy import ViewProviderWorkingPlaneProxy as _VP
                _VP(obj.ViewObject)
            FreeCAD.Console.PrintMessage(f"[cloud2section] Created proxy: {name}\\n")
        except Exception as e:
            FreeCAD.Console.PrintError(f"[cloud2section] WP proxy '{name}': {e}\\n")
            return None
    else:
        FreeCAD.Console.PrintMessage(f"[cloud2section] Updated proxy: {name}\\n")
    obj.Label     = name
    obj.Placement = placement
    try:
        obj.ViewObject.DisplaySize = display_size_mm
        obj.ViewObject.ArrowSize   = display_size_mm * 0.05
        obj.ViewObject.RestoreView = True
        obj.ViewObject.ViewData    = view_data
    except Exception:
        pass
    return obj


_PROXY_OFFSET_MM = 500.0   # working plane sits this far in front of the image

def _wp_proxy_facade(name, cx_mm, cy_mm, cz_mm, alpha_deg, xsize_mm, ysize_mm):
    """WP proxy in front of a vertical facade/section.
    Camera faces the facade orthographically, centred on the image.

    focalDistance is set to camera→proxy distance (not camera→image) so that
    FreeCAD's getPoint() returns a point exactly on the working plane, avoiding
    a parallax-magnified horizontal cursor offset that appears when focalDistance
    points to a different depth than the working plane.
    """
    a       = math.radians(alpha_deg)
    nx, ny  = math.sin(a), -math.cos(a)        # outward-normal XY unit vector
    rot     = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), alpha_deg).multiply(
              FreeCAD.Rotation(FreeCAD.Vector(1, 0, 0), 90))
    placement = FreeCAD.Placement(
        FreeCAD.Vector(cx_mm + _PROXY_OFFSET_MM*nx,
                       cy_mm + _PROXY_OFFSET_MM*ny, cz_mm), rot)
    # Coin3D ViewData: [px,py,pz, qx,qy,qz,qw, near,far,aspect,focal,height, 0=ortho]
    diag         = math.hypot(xsize_mm, ysize_mm)
    cam_d        = diag + 5000.0                    # camera to image-center distance
    focal_d      = cam_d - _PROXY_OFFSET_MM         # camera to working-plane distance
    a2, s = a / 2.0, math.sqrt(2.0) / 2.0
    q = [math.cos(a2)*s, math.sin(a2)*s, math.sin(a2)*s, math.cos(a2)*s]
    vd = [cx_mm + cam_d*nx, cy_mm + cam_d*ny, cz_mm,
          q[0], q[1], q[2], q[3],
          10.0, cam_d*2 + diag, 1.778, focal_d,
          max(ysize_mm, xsize_mm / 1.778) * 1.1, 0.0]
    return _upsert_wp_proxy(name, placement, vd)


def _wp_proxy_plan(name, cx_mm, cy_mm, cz_mm, xsize_mm, ysize_mm):
    """WP proxy for a horizontal plan. Camera looks straight down."""
    placement = FreeCAD.Placement(
        FreeCAD.Vector(cx_mm, cy_mm, cz_mm), FreeCAD.Rotation())
    diag  = math.hypot(xsize_mm, ysize_mm)
    cam_d = diag + 5000.0
    # Identity quaternion = Coin3D top-down view (camera looks in -Z, up is +Y)
    vd = [cx_mm, cy_mm, cz_mm + cam_d,
          0.0, 0.0, 0.0, 1.0,
          10.0, cam_d*2 + diag, 1.778, cam_d,
          max(xsize_mm, ysize_mm) * 1.1, 0.0]
    return _upsert_wp_proxy(name, placement, vd)


def _add_to_group(group, *objs):
    for obj in objs:
        if obj is not None and obj not in group.Group:
            group.addObject(obj)

'''

_MACRO_FOOTER = '''\

doc.recompute()
try:
    FreeCADGui.activeDocument().activeView().viewIsometric()
    FreeCADGui.SendMsgToActiveView("ViewFit")
except Exception:
    pass
FreeCAD.Console.PrintMessage(
    "[cloud2section] Done — {n} section(s) loaded.\\n"
    "  Double-click any proxy (c2s_<name>_wp) to align working plane + camera.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path) -> None:
    """Read sections.json and write a FreeCAD macro to macro_path."""
    with open(metadata_path) as f:
        meta = json.load(f)

    images = meta["images"]
    lines  = [_MACRO_HEADER]

    for item in images:
        is_vertical = item["type"] in ("facade", "section")
        c     = item["center_mm"]
        fc    = item["fc_name"]
        label = f"{item['type'].capitalize()}: {item['name']}"
        fp    = repr(str(Path(item["filepath"]).resolve()))

        lines.append(f"# ── {item['type'].upper()}: {item['name']}")

        lines.append(f"_grp = _upsert_group({repr(fc + '_grp')}, {repr(label)})")

        lines.append(f"_img = _upsert_plane(")
        lines.append(f"    {repr(fc)}, {fp},")
        lines.append(f"    {c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f},")
        lines.append(f"    {item['xsize_mm']:.3f}, {item['ysize_mm']:.3f},")
        lines.append(f"    {item['alpha_deg']:.4f}, {is_vertical},")
        lines.append(f")")

        if is_vertical:
            lines.append(f"_proxy = _wp_proxy_facade(")
            lines.append(f"    {repr(fc + '_wp')},")
            lines.append(f"    {c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f},")
            lines.append(f"    {item['alpha_deg']:.4f},")
            lines.append(f"    {item['xsize_mm']:.3f}, {item['ysize_mm']:.3f},")
            lines.append(f")")
        else:
            lines.append(f"_proxy = _wp_proxy_plan(")
            lines.append(f"    {repr(fc + '_wp')},")
            lines.append(f"    {c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f},")
            lines.append(f"    {item['xsize_mm']:.3f}, {item['ysize_mm']:.3f},")
            lines.append(f")")

        lines.append(f"_add_to_group(_grp, _img, _proxy)")
        lines.append("")

    # Visibility loop (matches original 02cecea style):
    # For each facade/section proxy, save per-proxy visibility state so
    # double-clicking a proxy shows only its group and hides the others.
    # writeState() saves group visibility but may overwrite ViewData, so
    # we restore ViewData immediately after.
    all_grps = [item["fc_name"] + "_grp" for item in images]
    proxy_pairs = [
        (item["fc_name"] + "_wp", item["fc_name"] + "_grp")
        for item in images
        if item["type"] in ("facade", "section", "plan")
    ]
    if proxy_pairs:
        lines.append("# ── save per-proxy visibility + camera state")
        lines.append(f"_all_grp_names = {repr(all_grps)}")
        lines.append(f"_proxy_grp_pairs = {repr(proxy_pairs)}")
        lines.append("if FreeCAD.GuiUp:")
        lines.append("    _all_grps = {n: doc.getObject(n) for n in _all_grp_names}")
        lines.append("    for _wp_name, _own_grp in _proxy_grp_pairs:")
        lines.append("        _wp = doc.getObject(_wp_name)")
        lines.append("        if _wp is None:")
        lines.append("            continue")
        lines.append("        _saved_vd = None")
        lines.append("        try:")
        lines.append("            _saved_vd = list(_wp.ViewObject.ViewData)")
        lines.append("        except Exception:")
        lines.append("            pass")
        lines.append("        for _n, _g in _all_grps.items():")
        lines.append("            if _g and _g.ViewObject:")
        lines.append("                _g.ViewObject.Visibility = (_n == _own_grp)")
        lines.append("        try:")
        lines.append("            _wp.ViewObject.Proxy.writeState()")
        lines.append("        except Exception:")
        lines.append("            pass")
        lines.append("        if _saved_vd:")
        lines.append("            try:")
        lines.append("                _wp.ViewObject.ViewData    = _saved_vd")
        lines.append("                _wp.ViewObject.RestoreView = True")
        lines.append("            except Exception:")
        lines.append("                pass")
        lines.append("    for _g in _all_grps.values():")
        lines.append("        if _g and _g.ViewObject:")
        lines.append("            _g.ViewObject.Visibility = True")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(images)))
    macro_path.write_text("\n".join(lines), encoding="utf-8")
