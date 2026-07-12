"""
Derive per-page-kind variants of the TechDraw title-block SVG template.

TechDraw's ``DrawSVGTemplate`` can only substitute ``EditableTexts`` -- it
cannot show/hide or rotate SVG groups per page. So the macro generator calls
``derive_page_templates()`` at generation time to write two project-specific
sidecar SVGs next to the rendered images (``<output_dir>``):

- ``<stem>_plan.svg``  -- for floor-plan pages: the north sign kept, rotated
  about its own center by the project's ``north_deg``; only the scale bar
  matching the project ``scale`` kept.
- ``<stem>_elev.svg``  -- for facade/section pages: the north sign removed;
  same scale-bar selection.

The source template is never modified. Elements are matched by ``id``:
``NorthSign`` (the needle group; its needle wires ``Wire001``/``Wire002``
define the rotation center), ``Block_Scale_bar_50`` and
``Block_Scale_bar_100``. A template missing an id degrades gracefully (that
manipulation is skipped with a warning). A missing/unreadable template file
passes the original path through unchanged for both kinds -- same convention
as ``freecad_macro._prepare_image`` for missing PNGs.

Rotation sign: SVG ``rotate()`` is clockwise on the y-down SVG canvas, i.e.
clockwise as seen on the printed page -- which is exactly the project spec
for ``north_deg`` (degrees clockwise from project +Y = up on the plan), so
the angle is used directly.
"""

import copy
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

_NORTH_SIGN_ID = "NorthSign"
_NEEDLE_IDS = ("Wire001", "Wire002")
_SCALE_BAR_IDS = {"1:50": "Block_Scale_bar_50", "1:100": "Block_Scale_bar_100"}

# Namespaces that must survive re-serialization byte-comparably enough for
# FreeCAD: the freecad:editable attributes especially. Any additional
# namespaces declared in the file are registered dynamically at parse time.
_KNOWN_NS = {
    "": "http://www.w3.org/2000/svg",
    "freecad": "https://www.freecad.org/wiki/index.php?title=Svg_Namespace",
    "xlink": "http://www.w3.org/1999/xlink",
    "inkscape": "http://www.inkscape.org/namespaces/inkscape",
    "sodipodi": "http://sodipodi.sourceforge.net/DTD/sodipodi-0.0.dtd",
}

_TRANSFORM_RE = re.compile(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)")
_NUM_RE = re.compile(r"[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?")


def _parse_transform(text: str) -> tuple[float, float, float, float, float, float]:
    """Compose an SVG transform attribute into one (a, b, c, d, e, f) matrix."""
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for func, args in _TRANSFORM_RE.findall(text or ""):
        vals = [float(v) for v in _NUM_RE.findall(args)]
        if func == "matrix" and len(vals) == 6:
            n = tuple(vals)
        elif func == "translate":
            tx = vals[0]
            ty = vals[1] if len(vals) > 1 else 0.0
            n = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif func == "scale":
            sx = vals[0]
            sy = vals[1] if len(vals) > 1 else sx
            n = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif func == "rotate":
            ang = math.radians(vals[0])
            ca, sa = math.cos(ang), math.sin(ang)
            n = (ca, sa, -sa, ca, 0.0, 0.0)
            if len(vals) == 3:
                cx, cy = vals[1], vals[2]
                # rotate(a, cx, cy) = translate(cx, cy) rotate(a) translate(-cx, -cy)
                n = (ca, sa, -sa, ca,
                     cx - ca * cx + sa * cy, cy - sa * cx - ca * cy)
        else:
            raise ValueError(f"unsupported transform: {func}({args})")
        a1, b1, c1, d1, e1, f1 = m
        a2, b2, c2, d2, e2, f2 = n
        m = (
            a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1,
        )
    return m


def _apply(m: tuple, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _path_points(d: str) -> list[tuple[float, float]]:
    """Vertex list of a path's M/L/H/V (abs+rel) commands.

    Only the simple line commands the template's needle wires use are
    supported; anything else raises so the caller can fall back to an
    unrotated north sign instead of guessing a wrong center.
    """
    tokens = re.findall(r"[MmLlHhVvZz]|" + _NUM_RE.pattern, d)
    pts: list[tuple[float, float]] = []
    x = y = 0.0
    cmd = None
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.isalpha():
            if t in "Zz":
                i += 1
                continue
            if t not in "MmLlHhVv":
                raise ValueError(f"unsupported path command: {t}")
            cmd = t
            i += 1
            continue
        if cmd is None:
            raise ValueError("path data does not start with a command")
        if cmd in "MmLl":
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            i += 2
            if cmd.islower():
                nx, ny = x + nx, y + ny
            x, y = nx, ny
            # Successive coordinate pairs after M/m are implicit LineTos.
            if cmd == "M":
                cmd = "L"
            elif cmd == "m":
                cmd = "l"
        elif cmd in "Hh":
            nx = float(tokens[i])
            i += 1
            x = x + nx if cmd == "h" else nx
        else:  # V/v
            ny = float(tokens[i])
            i += 1
            y = y + ny if cmd == "v" else ny
        pts.append((x, y))
    return pts


def _iter_with_parent(root: ET.Element):
    for parent in root.iter():
        for child in list(parent):
            yield parent, child


def _find_by_id(root: ET.Element, el_id: str):
    """Return (parent, element) for the element with the given id, or None."""
    if root.get("id") == el_id:
        return None, root
    for parent, child in _iter_with_parent(root):
        if child.get("id") == el_id:
            return parent, child
    return None


def _needle_center(north_sign: ET.Element) -> tuple[float, float]:
    """Center of the needle wires' bbox, in the north-sign group's own frame.

    The "N" label is deliberately excluded: rotating about the needle keeps
    the needle in place and swings the label around its tip with it.
    """
    xs: list[float] = []
    ys: list[float] = []

    def walk(el: ET.Element, m: tuple):
        tf = el.get("transform")
        if tf:
            m = _compose(m, _parse_transform(tf))
        if el.tag.endswith("}path") or el.tag == "path":
            for px, py in _path_points(el.get("d", "")):
                tx, ty = _apply(m, px, py)
                xs.append(tx)
                ys.append(ty)
        for child in el:
            walk(child, m)

    ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    found = False
    for child in north_sign.iter():
        if child.get("id") in _NEEDLE_IDS:
            found = True
            walk(child, ident)
    if not found or not xs:
        raise ValueError(f"no needle wires {_NEEDLE_IDS} under '{_NORTH_SIGN_ID}'")
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def _compose(m1: tuple, m2: tuple) -> tuple:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1,
    )


def _remove_by_id(root: ET.Element, el_id: str) -> bool:
    hit = _find_by_id(root, el_id)
    if hit is None or hit[0] is None:
        return False
    parent, el = hit
    parent.remove(el)
    return True


def _register_namespaces(template_path: Path) -> None:
    ns = dict(_KNOWN_NS)
    try:
        for _event, (prefix, uri) in ET.iterparse(str(template_path), events=("start-ns",)):
            ns[prefix] = uri
    except ET.ParseError:
        pass  # the real parse below reports the error
    for prefix, uri in ns.items():
        # Inkscape declares the SVG namespace twice ("" and "svg:"); keep the
        # default prefix so elements don't serialize as <svg:g>.
        if uri == _KNOWN_NS[""] and prefix != "":
            continue
        ET.register_namespace(prefix, uri)


def derive_page_templates(
    template_path: Path,
    out_dir: Path,
    scale: str,
    north_deg: float,
) -> tuple[dict[str, Path], list[str]]:
    """Write the per-kind template variants; return their paths + warnings.

    Returns ``({"plan": path, "other": path}, warnings)``. On a
    missing/unparseable source template both kinds fall back to the original
    ``template_path`` (with a warning), so the macro still gets a page.
    """
    template_path = Path(template_path)
    passthrough = {"plan": template_path, "other": template_path}
    warnings: list[str] = []
    if not template_path.is_file():
        warnings.append(f"template not found, page variants skipped: {template_path}")
        return passthrough, warnings

    _register_namespaces(template_path)
    try:
        source = ET.parse(str(template_path))
    except ET.ParseError as exc:
        warnings.append(f"template not parseable as SVG ({exc}), page variants skipped: "
                        f"{template_path}")
        return passthrough, warnings

    # Scale bars: keep only the bar matching the project scale, on every page.
    keep_bar = _SCALE_BAR_IDS.get(scale)
    if keep_bar is None:
        warnings.append(f"no scale bar known for scale '{scale}'; all bars removed")
    root = source.getroot()
    for bar_scale, bar_id in _SCALE_BAR_IDS.items():
        if bar_id == keep_bar:
            if _find_by_id(root, bar_id) is None:
                warnings.append(f"template has no '{bar_id}' group; "
                                f"no scale bar will show at {bar_scale}")
            continue
        _remove_by_id(root, bar_id)

    has_north = _find_by_id(root, _NORTH_SIGN_ID) is not None
    if not has_north:
        warnings.append(f"template has no '{_NORTH_SIGN_ID}' group; "
                        "north sign unavailable on plan pages")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = template_path.stem
    out_paths = {"plan": out_dir / f"{stem}_plan.svg", "other": out_dir / f"{stem}_elev.svg"}

    for kind, out_path in out_paths.items():
        tree = copy.deepcopy(source)
        root = tree.getroot()
        if kind == "other":
            _remove_by_id(root, _NORTH_SIGN_ID)
        elif has_north and north_deg % 360.0 != 0.0:
            _parent, north = _find_by_id(root, _NORTH_SIGN_ID)
            try:
                cx, cy = _needle_center(north)
            except ValueError as exc:
                warnings.append(f"north sign not rotated ({exc})")
            else:
                rot = f"rotate({north_deg:g},{cx:.4f},{cy:.4f})"
                prev = north.get("transform")
                north.set("transform", f"{prev} {rot}" if prev else rot)
        tree.write(str(out_path), encoding="utf-8", xml_declaration=True)
    return out_paths, warnings
