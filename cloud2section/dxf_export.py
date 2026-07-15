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
e.g. a 12000×6000 RGB PNG). ``_prepare_image`` therefore writes a downsampled
``<name>_dxfview.png`` sidecar next to the original when a render exceeds the
budget, and the DXF references the sidecar instead (the full-resolution PNG
stays untouched for FreeCAD/print use).
"""

from __future__ import annotations

import os
from pathlib import Path

import ezdxf
from PIL import Image

from .layout import ElementLayout, Layout

# Our renders are large but trusted local files; PIL's decompression-bomb
# limit (~89 MP) is below a routine 5 mm/px facade render.
Image.MAX_IMAGE_PIXELS = None

# Stay safely under Qt's ~128 MB decoded-image allocation limit.
_CAD_DECODE_BUDGET = 96 * 1024 * 1024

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


def _decoded_bytes(size: tuple[int, int], mode: str) -> int:
    """Estimate the decoded in-memory size a CAD will allocate."""
    w, h = size
    bpp = {"L": 1, "1": 1, "LA": 2}.get(mode, 4)  # else RGB/RGBA/P etc.: 4
    return w * h * bpp


def _prepare_image(filepath: str, warnings: list[str],
                   owner: str) -> tuple[str, tuple[int, int]] | None:
    """Path + pixel size of the image the DXF should reference.

    Returns the original PNG when it fits the CAD decode budget; otherwise
    writes (or reuses) a downsampled ``<stem>_dxfview.png`` sidecar next to it
    and returns that. None if the file is missing/unreadable."""
    src = Path(filepath)
    try:
        with Image.open(src) as im:
            size, mode = im.size, im.mode
            if _decoded_bytes(size, mode) <= _CAD_DECODE_BUDGET:
                return filepath, size
            scale = (_CAD_DECODE_BUDGET / _decoded_bytes(size, mode)) ** 0.5
            new_size = (max(1, int(size[0] * scale)),
                        max(1, int(size[1] * scale)))
            sidecar = src.with_name(src.stem + "_dxfview.png")
            if (not sidecar.is_file()
                    or sidecar.stat().st_mtime < src.stat().st_mtime):
                im.resize(new_size, Image.Resampling.LANCZOS).save(sidecar)
            warnings.append(
                f"{owner}: {src.name} ({size[0]}x{size[1]}) exceeds what most "
                f"CADs can display — DXF references a downsampled copy "
                f"{sidecar.name} ({new_size[0]}x{new_size[1]}); the full-"
                "resolution PNG is unchanged."
            )
            return str(sidecar), new_size
    except OSError:
        return None


def _new_doc():
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4          # millimetres
    return doc


def _add_element(msp, doc, el: ElementLayout, layer: str, arm: float,
                 dxf_dir: Path, warnings: list[str],
                 dx: float = 0.0, dy: float = 0.0):
    """Emit one element's image/datums/section-line, translated by (dx, dy)."""
    attribs = {"layer": layer}

    # ── image (external raster reference, path relative to the DXF) ─────────
    img = el.image
    prepared = _prepare_image(img.filepath, warnings, el.name)
    if prepared is None:
        warnings.append(
            f"{el.name}: image not found or unreadable: {img.filepath} "
            "(reference written anyway — regenerate with 'cloud2section run')"
        )
        ref_path = img.filepath
        px = (max(int(img.xsize), 1), max(int(img.ysize), 1))
    else:
        ref_path, px = prepared
    try:
        rel = os.path.relpath(ref_path, dxf_dir)
    except ValueError:                   # different Windows drive
        rel = ref_path
    image_def = doc.add_image_def(filename=Path(rel).as_posix(),
                                  size_in_pixel=px)
    msp.add_image(
        image_def=image_def,
        insert=(img.cx - img.xsize / 2 + dx, img.cy - img.ysize / 2 + dy, 0),
        size_in_units=(img.xsize, img.ysize),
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


def write_dxf(layout: Layout, dxf_path: Path) -> list[str]:
    """Write the combined layout sheet to dxf_path. Returns warnings."""
    warnings: list[str] = []
    doc = _new_doc()
    msp = doc.modelspace()

    layers = _layer_names(layout)
    for lname in layers.values():
        doc.layers.add(lname)
    if layout.z0_line is not None:
        doc.layers.add("Z0")

    for el in layout.elements:
        _add_element(msp, doc, el, layers[el.name], layout.arm,
                     dxf_path.parent, warnings)

    if layout.z0_line is not None:
        z0 = layout.z0_line
        msp.add_line((z0.x1, z0.y1, 0), (z0.x2, z0.y2, 0),
                     dxfattribs={"layer": "Z0", "lineweight": 25})

    doc.saveas(dxf_path)
    return warnings


def write_dxf_split(layout: Layout,
                    out_dir: Path) -> tuple[list[Path], list[str]]:
    """One DXF per element in out_dir (next to the PNGs; basename image refs).

    Verticals are translated to element-local coordinates (P1 at X=0, real
    Z=0 at Y=0, with a local Z0 line); plans keep real-world XY. Returns
    (written paths, warnings)."""
    warnings: list[str] = []
    written: list[Path] = []
    layers = _layer_names(layout)

    for el in layout.elements:
        doc = _new_doc()
        msp = doc.modelspace()
        layer = layers[el.name]
        doc.layers.add(layer)

        dx, dy = -el.anchor_x, -el.anchor_y
        _add_element(msp, doc, el, layer, layout.arm, out_dir, warnings,
                     dx=dx, dy=dy)

        if el.kind != "plan":
            # Local Z0 line at Y=0 (real-world Z=0), spanning the image width
            # plus the same margin as the sheet's global Z0 line.
            doc.layers.add("Z0")
            img = el.image
            x1 = img.cx - img.xsize / 2 + dx - layout.cross_offset
            x2 = img.cx + img.xsize / 2 + dx + layout.cross_offset
            msp.add_line((x1, 0, 0), (x2, 0, 0),
                         dxfattribs={"layer": "Z0", "lineweight": 25})

        path = out_dir / f"{layer}.dxf"
        doc.saveas(path)
        written.append(path)

    return written, warnings
