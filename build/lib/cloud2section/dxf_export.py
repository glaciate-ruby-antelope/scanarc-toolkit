"""
DXF export of the flat section layout.

Two outputs, both from the same ``layout.Layout``:

- ``write_dxf`` — the combined sheet: every image, datum cross, section line
  and the Z0 Level line at the same flat coordinates as the FreeCAD macro,
  PNGs referenced relative to the DXF (``sections/<name>.png`` from a
  project-root DXF).
- ``write_dxf_split`` — one DXF **per element**, written next to the PNGs
  (basename-only image reference — the most portable convention, used by e.g.
  PointCab). Verticals are in element-local coordinates: X = distance along
  the section line from P1, Y = real-world elevation (Z=0 at Y=0, marked by a
  local Z0 line); the element's datum pair keeps its sheet-frame offset below
  the image so the plan-overlay alignment (|A-B|) still works. Plans keep
  their real-world XY.

Everything is flat 2D at z=0, in millimetres ($INSUNITS=4), DXF R2010.

CAD image-size limit: Qt-based CADs (QCAD, LibreCAD) silently refuse raster
images whose *decoded* size exceeds the Qt image-allocation limit (~128 MB —
e.g. a 12000×6000 RGB PNG). ``layout.compute_image_tiles`` (shared with
``freecad_macro.py``/``ifc_export.py`` — see its docstring) therefore splits
an oversized render into a grid of lossless 5x5 m tiles and each element emits
one IMAGE/IMAGEDEF pair per tile instead of one for the whole render (the
full-resolution PNG stays untouched; only the tile crops are new files).
"""

from __future__ import annotations

import os
from pathlib import Path

import ezdxf

from .layout import ElementLayout, Layout, compute_image_tiles
from .project import origin_text_lines, z0_altitude_text

# Characters DXF table names must not contain (plus backtick for safety).
_DXF_BAD = set('<>/\\":;?*|=`')

# Annotation text height in model mm: a 1.75 mm (5 pt) print em times the
# scale denominator — 175 mm at the default 1:100, printing back at 5 pt.
# Same sizing as the FreeCAD macro's origin/Z0 Draft::Text annotations
# (freecad_macro._ANNOTATION_FONT_MM x ScaleMultiplier — half the section
# letter tags' 3.5 mm em, user request).
_TEXT_EM_PRINT_MM = 1.75
_DEFAULT_SCALE_DENOM = 100
# Placement offsets shared with freecad_macro.py's Draft::Text annotations
# (kept as literals here — importing them would drag the macro module in for
# two numbers; a mismatch only shifts a label a few cm).
_ORIGIN_TEXT_X_MM = 400.0
_ORIGIN_TEXT_Y_MM = 250.0
_Z0_TEXT_LIFT_MM = 150.0


def _scale_denom(proj) -> int:
    scale = getattr(proj, "scale", None) or ""
    try:
        return int(str(scale).split(":")[1])
    except (IndexError, ValueError):
        return _DEFAULT_SCALE_DENOM


def _text_height(proj) -> float:
    return _TEXT_EM_PRINT_MM * _scale_denom(proj)


def _add_mtext(msp, lines_or_text, x: float, y: float, height: float,
               layer: str):
    """Multi-line annotation, top-left-anchored at (x, y) so lines flow
    downward — matching Draft::Text's multiline convention in the macro."""
    if isinstance(lines_or_text, str):
        content = lines_or_text
    else:
        content = "\\P".join(lines_or_text)   # MTEXT paragraph break
    mtext = msp.add_mtext(content, dxfattribs={
        "layer": layer, "char_height": height,
        "attachment_point": 1,               # top-left
    })
    mtext.set_location((x, y, 0))
    return mtext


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


def _new_doc():
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4          # millimetres
    return doc


def _add_element(msp, doc, el: ElementLayout, layer: str, arm: float,
                 dxf_dir: Path, warnings: list[str],
                 dx: float = 0.0, dy: float = 0.0, tile: bool = True):
    """Emit one element's image/datums/section-line, translated by (dx, dy)."""
    attribs = {"layer": layer}

    # ── image(s) (external raster reference(s), path relative to the DXF) ───
    # An oversized render is split into several lossless tiles by default
    # (see layout.compute_image_tiles; `tile` is the project's tile_big_png
    # setting -- False falls back to the old single downsampled sidecar).
    # The common case is a single tile identical to the whole element image.
    img = el.image
    for t in compute_image_tiles(img, warnings, tile=tile):
        if not Path(t.filepath).is_file():
            warnings.append(
                f"{el.name}: image not found or unreadable: {t.filepath} "
                "(reference written anyway — regenerate with 'cloud2section run')"
            )
        try:
            rel = os.path.relpath(t.filepath, dxf_dir)
        except ValueError:                   # different Windows drive
            rel = t.filepath
        image_def = doc.add_image_def(filename=Path(rel).as_posix(),
                                      size_in_pixel=(t.px_w, t.px_h))
        msp.add_image(
            image_def=image_def,
            insert=(t.cx - t.xsize / 2 + dx, t.cy - t.ysize / 2 + dy, 0),
            size_in_units=(t.xsize, t.ysize),
            rotation=0,
            dxfattribs=attribs,
        )

    # ── datum crosses (2 lines + centre point, same arm as the macro) ───────
    for datum in (el.datum_a, el.datum_b):
        cx, cy = datum.cx + dx, datum.cy + dy
        msp.add_line((cx - arm, cy, 0), (cx + arm, cy, 0), dxfattribs=attribs)
        msp.add_line((cx, cy - arm, 0), (cx, cy + arm, 0), dxfattribs=attribs)
        msp.add_point((cx, cy, 0), dxfattribs=attribs)

    # ── section line (facades/sections only) ────────────────────────────────
    if el.section_line is not None:
        sl = el.section_line
        msp.add_line((sl.x1 + dx, sl.y1 + dy, 0), (sl.x2 + dx, sl.y2 + dy, 0),
                     dxfattribs={"layer": layer, "lineweight": 35})


def write_dxf(layout: Layout, dxf_path: Path, proj=None) -> list[str]:
    """Write the combined layout sheet to dxf_path. Returns warnings.

    `proj` (optional) contributes the georeference annotations mirroring the
    FreeCAD macro's: the LV95 origin text next to each plan's real-world
    origin (project origin = sheet (0,0) for plans) and the altitude text
    above the Z0 line — both only for the Site fields actually set."""
    warnings: list[str] = []
    doc = _new_doc()
    msp = doc.modelspace()

    origin_lines = origin_text_lines(proj) if proj is not None else []
    z0_text = z0_altitude_text(proj) if proj is not None else None
    text_h = _text_height(proj)
    tile_big_png = bool(getattr(proj, "tile_big_png", False)) if proj is not None else False

    layers = _layer_names(layout)
    for lname in layers.values():
        doc.layers.add(lname)
    if layout.z0_line is not None:
        doc.layers.add("Z0")

    for el in layout.elements:
        _add_element(msp, doc, el, layers[el.name], layout.arm,
                     dxf_path.parent, warnings, tile=tile_big_png)
        if el.kind == "plan" and origin_lines:
            # +text_h: MTEXT anchors top-left, Draft::Text at the first
            # line's baseline — lift the top so both first lines coincide.
            _add_mtext(msp, origin_lines, _ORIGIN_TEXT_X_MM,
                       _ORIGIN_TEXT_Y_MM + text_h, text_h, layers[el.name])

    if layout.z0_line is not None:
        z0 = layout.z0_line
        msp.add_line((z0.x1, z0.y1, 0), (z0.x2, z0.y2, 0),
                     dxfattribs={"layer": "Z0", "lineweight": 25})
        if z0_text is not None:
            _add_mtext(msp, z0_text, z0.x1,
                       z0.y1 + _Z0_TEXT_LIFT_MM + text_h, text_h, "Z0")

    doc.saveas(dxf_path)
    return warnings


def write_dxf_split(layout: Layout, out_dir: Path,
                    proj=None) -> tuple[list[Path], list[str]]:
    """One DXF per element in out_dir (next to the PNGs; basename image refs).

    Verticals are translated to element-local coordinates (P1 at X=0, real
    Z=0 at Y=0, with a local Z0 line); plans keep real-world XY. `proj`
    (optional) contributes the LV95 origin / Z0 altitude annotations, same
    as `write_dxf`. Returns (written paths, warnings)."""
    warnings: list[str] = []
    written: list[Path] = []
    layers = _layer_names(layout)

    origin_lines = origin_text_lines(proj) if proj is not None else []
    z0_text = z0_altitude_text(proj) if proj is not None else None
    text_h = _text_height(proj)
    tile_big_png = bool(getattr(proj, "tile_big_png", False)) if proj is not None else False

    for el in layout.elements:
        doc = _new_doc()
        msp = doc.modelspace()
        layer = layers[el.name]
        doc.layers.add(layer)

        dx, dy = -el.anchor_x, -el.anchor_y
        _add_element(msp, doc, el, layer, layout.arm, out_dir, warnings,
                     dx=dx, dy=dy, tile=tile_big_png)

        if el.kind == "plan":
            if origin_lines:
                # Plans keep real-world XY, so the project origin is (0,0)
                # here too (+text_h: see write_dxf).
                _add_mtext(msp, origin_lines, _ORIGIN_TEXT_X_MM,
                           _ORIGIN_TEXT_Y_MM + text_h, text_h, layer)
        else:
            # Local Z0 line at Y=0 (real-world Z=0), spanning the image width
            # plus the same margin as the sheet's global Z0 line.
            doc.layers.add("Z0")
            img = el.image
            x1 = img.cx - img.xsize / 2 + dx - layout.cross_offset
            x2 = img.cx + img.xsize / 2 + dx + layout.cross_offset
            msp.add_line((x1, 0, 0), (x2, 0, 0),
                         dxfattribs={"layer": "Z0", "lineweight": 25})
            if z0_text is not None:
                _add_mtext(msp, z0_text, x1,
                           _Z0_TEXT_LIFT_MM + text_h, text_h, "Z0")

        # Filename mirrors the element's own rendered PNG (basename stem) --
        # that already carries the drawing-number prefix when the project
        # numbers filenames (e.g. "202 Südfassade.png" -> "202 Südfassade.dxf"),
        # matching the Level label in the FreeCAD macro. Falls back to the
        # sanitized DXF layer name (== the plain element name) only if the
        # image path is somehow unusable as a filename.
        stem = _sanitize_layer(Path(el.image.filepath).stem) or layer
        path = out_dir / f"{stem}.dxf"
        doc.saveas(path)
        written.append(path)

    return written, warnings
