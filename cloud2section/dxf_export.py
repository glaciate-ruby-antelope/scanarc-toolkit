"""
DXF export of the flat section layout.

Writes the same flat 2D layout the FreeCAD macro builds (plans at real-world
XY, datum crosses, section lines, images, Z0 Level line) to a DXF file that
any CAD can open.  The PNGs are referenced as external raster images
(IMAGE/IMAGEDEF entities) with paths **relative to the DXF file**, so a DXF at
the project root points at ``sections/<name>.png`` and the project folder
stays portable.

Unlike the macro, the DXF is a one-shot snapshot: re-export after changing
sections.  Everything is drawn flat at z=0 (the macro's Z=-100 mm is a
FreeCAD-only stacking trick), in millimetres ($INSUNITS=4).

Layer scheme: one layer per element (its image + datum crosses + section
line), named after the element, plus a ``Z0`` layer for the Z0 Level line.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

import ezdxf
from PIL import Image

from .layout import Layout

# Characters DXF table names must not contain (plus backtick for safety).
_DXF_BAD = set('<>/\\":;?*|=`')


def _sanitize_layer(name: str) -> str:
    s = "".join("_" if ch in _DXF_BAD else ch for ch in name).strip()
    return s or "Layer"


def _layer_names(layout: Layout) -> dict[str, str]:
    """Element name -> DXF layer name, sanitized and de-duplicated."""
    result: dict[str, str] = {}
    used = {"Z0"}
    for el in layout.elements:
        base = _sanitize_layer(el.name)
        cand, i = base, 1
        while cand.lower() in {u.lower() for u in used}:
            i += 1
            cand = f"{base}_{i}"
        used.add(cand)
        result[el.name] = cand
    return result


def _png_pixel_size(filepath: str) -> tuple[int, int] | None:
    """(width, height) in pixels, or None if the file can't be read."""
    try:
        with Image.open(filepath) as im:
            return im.size
    except OSError:
        return None


def write_dxf(layout: Layout, dxf_path: Path) -> list[str]:
    """Write the layout to dxf_path. Returns human-readable warnings."""
    warnings: list[str] = []
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4          # millimetres
    msp = doc.modelspace()

    layers = _layer_names(layout)
    for lname in layers.values():
        doc.layers.add(lname)
    if layout.z0_line is not None:
        doc.layers.add("Z0")

    arm = layout.arm
    for el in layout.elements:
        layer = layers[el.name]
        attribs = {"layer": layer}

        # ── image (external raster reference, path relative to the DXF) ──────
        img = el.image
        px = _png_pixel_size(img.filepath)
        if px is None:
            warnings.append(
                f"{el.name}: image not found or unreadable: {img.filepath} "
                "(reference written anyway — regenerate with 'cloud2section run')"
            )
            px = (max(int(img.xsize), 1), max(int(img.ysize), 1))
        try:
            rel = os.path.relpath(img.filepath, dxf_path.parent)
        except ValueError:            # different Windows drive
            rel = img.filepath
        image_def = doc.add_image_def(
            filename=str(PurePosixPath(Path(rel).as_posix())),
            size_in_pixel=px,
        )
        msp.add_image(
            image_def=image_def,
            insert=(img.cx - img.xsize / 2, img.cy - img.ysize / 2, 0),
            size_in_units=(img.xsize, img.ysize),
            rotation=0,
            dxfattribs=attribs,
        )

        # ── datum crosses (2 lines + centre point, same arm as the macro) ────
        for datum in (el.datum_a, el.datum_b):
            cx, cy = datum.cx, datum.cy
            msp.add_line((cx - arm, cy, 0), (cx + arm, cy, 0), dxfattribs=attribs)
            msp.add_line((cx, cy - arm, 0), (cx, cy + arm, 0), dxfattribs=attribs)
            msp.add_point((cx, cy, 0), dxfattribs=attribs)

        # ── section line (facades/sections only) ─────────────────────────────
        if el.section_line is not None:
            sl = el.section_line
            msp.add_line((sl.x1, sl.y1, 0), (sl.x2, sl.y2, 0),
                         dxfattribs={"layer": layer, "lineweight": 35})

    if layout.z0_line is not None:
        z0 = layout.z0_line
        msp.add_line((z0.x1, z0.y1, 0), (z0.x2, z0.y2, 0),
                     dxfattribs={"layer": "Z0", "lineweight": 25})

    doc.saveas(dxf_path)
    return warnings
