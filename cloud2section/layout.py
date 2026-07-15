"""
Flat 2D layout computation shared by every exporter (FCMacro, DXF, IFC).

Reads the ``sections.json`` metadata produced by ``cloud2section run`` and
computes the absolute placement (in mm, flat XY) of every primitive the
exporters emit: image planes, datum crosses, per-element section lines and the
global Z0 Level line.  Pure Python (plus Pillow, only for the shared CAD-image
sidecar prep below) — no FreeCAD, no ezdxf, no Qt.

The three-band layout itself (plans at real-world XY; datums + section lines;
images above their datum columns, sharing one Z=0 level) is documented in
detail in ``freecad_macro.py`` and CLAUDE.md; the numbers computed here are
exactly the ones the generated macro has always emitted.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

# Our renders are large but trusted local files; PIL's decompression-bomb
# limit (~89 MP) is below a routine 2 mm/px facade render.
Image.MAX_IMAGE_PIXELS = None


_Z_FLAT_MM            =  -100.0   # Z=-10 cm for all flat images
# The Z0 Level line crosses every image, so it sits slightly ABOVE the image
# plane (unlike datums/section lines, which never overlap an image) —
# otherwise FreeCAD draws it hidden underneath the opaque image planes.
_Z_LINE_LIFT_MM       =     1.0
# Spacing reference values, calibrated for a project ~_REF_SIZE_MM across.  At
# generation time they are all multiplied by `scale = char_size / _REF_SIZE_MM`
# (clamped to _MIN_SCALE), so small projects stay compact and large ones spread.
_CROSS_OFFSET_MM      =   800.0   # outset from plan bbox to datum centre
_GAP_BETWEEN_MM       =  1000.0   # horizontal gap between adjacent facade columns
_GAP_PLAN_MM          =  3000.0   # vertical gap between bands
_DATUM_ARM_MM         =  2000.0   # half-length of each datum cross line (4 m line)
_REF_SIZE_MM          = 30000.0   # reference project size → scale = 1.0
_MIN_SCALE            =     0.15  # floor so tiny projects keep usable spacing


def _ident(name: str) -> str:
    """FreeCAD-safe internal object name: alphanumerics only (no spaces/_)."""
    s = "".join(ch for ch in name if ch.isalnum())
    return s or "Item"


@dataclass(frozen=True)
class ImagePlacement:
    name: str          # internal object name, e.g. "EGImage"
    label: str         # display label, e.g. "EG Image"
    filepath: str      # absolute (resolved) PNG path
    cx: float          # centre, mm
    cy: float
    cz: float
    xsize: float       # mm
    ysize: float


@dataclass(frozen=True)
class DatumCross:
    name: str
    label: str
    cx: float          # centre, mm — arm length is Layout.arm (shared so the
    cy: float          # |A-B| plan/section separation guarantee holds)
    cz: float


@dataclass(frozen=True)
class LinePrim:
    name: str
    label: str
    x1: float          # mm
    y1: float
    x2: float
    y2: float
    z: float
    color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    width: float = 2.0


@dataclass(frozen=True)
class ElementLayout:
    name: str                        # element name from the TOML ("EG", "AA", …)
    kind: str                        # "plan" | "facade" | "section"
    image: ImagePlacement
    datum_a: DatumCross
    datum_b: DatumCross
    section_line: LinePrim | None    # None for plans
    # Sheet-frame anchor of this element's column: (fp1_x, image_zero) — where
    # P1/u=0 lands in X and where real-world Z=0 lands in Y.  Subtracting it
    # from the element's primitives yields element-local coordinates (image
    # lower-left at (u_min, v_min) mm, Z=0 at Y=0) — used by the per-element
    # DXF export.  (0, 0) for plans (they already sit at real-world XY).
    anchor_x: float = 0.0
    anchor_y: float = 0.0
    # Real-world P1/P2 picks (mm, same frame plans sit in), used to mark where
    # a facade/section's cut crosses a floor plan.  None for plans.
    p1_xy_mm: tuple[float, float] | None = None
    p2_xy_mm: tuple[float, float] | None = None


@dataclass(frozen=True)
class Layout:
    project: str                     # building label
    elements: list[ElementLayout]    # in sections.json image order
    z0_line: LinePrim | None         # None when there are no facades/sections
    arm: float                       # scaled _DATUM_ARM_MM (datum cross half-arm)
    cross_offset: float = 0.0        # scaled _CROSS_OFFSET_MM (Z0-line margin)


def load_layout(metadata_path: Path) -> Layout:
    """Read sections.json and compute the flat layout."""
    with open(metadata_path) as f:
        meta = json.load(f)
    return compute_layout(meta)


def compute_layout(meta: dict) -> Layout:
    """Compute absolute mm placements for every image/datum/line primitive."""
    images    = meta["images"]
    proj_name = (meta.get("project") or "").strip() or "Building"
    plans     = [img for img in images if img["type"] == "plan"]
    verticals = [img for img in images if img["type"] in ("facade", "section")]

    # ── Combined bounding box of all floor plans ──────────────────────────────
    # Datum A (bottom-left) and Datum B (top-right) are shared by ALL groups.
    if plans:
        all_px_min = min(p["center_mm"][0] - p["xsize_mm"] / 2 for p in plans)
        all_px_max = max(p["center_mm"][0] + p["xsize_mm"] / 2 for p in plans)
        all_py_min = min(p["center_mm"][1] - p["ysize_mm"] / 2 for p in plans)
        all_py_max = max(p["center_mm"][1] + p["ysize_mm"] / 2 for p in plans)
    else:
        # No plans: place datums at a fallback position
        all_px_min = all_px_max = all_py_min = all_py_max = 0.0

    # ── Project scale ─────────────────────────────────────────────────────────
    # All spacing (datum cross arms, band gaps, column gaps, outsets) scales with
    # the largest content dimension, so a small room stays compact and a big site
    # spreads out by the same proportions.
    extents = []
    if plans:
        extents += [all_px_max - all_px_min, all_py_max - all_py_min]
    extents += [v["xsize_mm"] for v in verticals]
    extents += [v["ysize_mm"] for v in verticals]
    char_size = max(extents) if extents else _REF_SIZE_MM
    scale = max(char_size / _REF_SIZE_MM, _MIN_SCALE)

    cross_offset = _CROSS_OFFSET_MM * scale
    gap_between  = _GAP_BETWEEN_MM  * scale
    gap_plan     = _GAP_PLAN_MM     * scale
    arm          = _DATUM_ARM_MM    * scale

    # Shared datum positions for every plan group (outset scales with the project)
    p1x = all_px_min - cross_offset   # bottom-left (Datum A)
    p1y = all_py_min - cross_offset
    p2x = all_px_max + cross_offset   # top-right (Datum B)
    p2y = all_py_max + cross_offset

    # ── Three-band layout for facades / sections ─────────────────────────────
    # Viewed from TOP (XY), increasing Y upward, three stacked bands:
    #   Band 1 (bottom): the floor plans at their real-world XY + plan datums.
    #   Band 2 (middle): per element, the two datum crosses (plan corners rigidly
    #                    mapped into this element's frame) + the section line
    #                    (the P1->P2 pick, horizontal, at the section-plane level).
    #   Band 3 (top):    per element, the rendered image + the global Z0 Level line.
    # Each element keeps ONE vertical column: its band-2 datums/line and its
    # band-3 image share the same horizontal anchor fp1_x (where P1 / u=0 lands),
    # so the image sits directly above its datums.  Columns are spaced by the full
    # datum-cross extent so adjacent crosses never overlap.
    vert_layout: list[dict] = []
    for v in verticals:
        p1 = v["p1_xy"]; p2 = v["p2_xy"]
        dx = p2[0] - p1[0]; dy = p2[1] - p1[1]
        pick_L = math.hypot(dx, dy) or 1.0
        ux, uy = dx / pick_L, dy / pick_L
        u_min  = v["u_min_m"]; u_max = v["u_max_m"]
        v_min  = v["v_min_m"]; v_max = v["v_max_m"]

        def _comp(px_mm, py_mm, _p1=p1, _ux=ux, _uy=uy):
            """World point (mm) -> (along, perp) in metres, relative to P1."""
            dxx = px_mm / 1000 - _p1[0]
            dyy = py_mm / 1000 - _p1[1]
            return (_ux * dxx + _uy * dyy, -_uy * dxx + _ux * dyy)

        uA, pA = _comp(p1x, p1y)   # plan Datum A mapped into this frame
        uB, pB = _comp(p2x, p2y)   # plan Datum B mapped into this frame

        # Horizontal extent of the column, relative to fp1_x (mm):
        # image span, section line (0..pick_L) and both datum crosses (±arm).
        left_rel  = min(u_min * 1000, 0.0, uA * 1000 - arm, uB * 1000 - arm)
        right_rel = max(u_max * 1000, pick_L * 1000, uA * 1000 + arm, uB * 1000 + arm)
        # Band-2 vertical extent relative to the shared datum centreline (mm):
        # the section line at perp=0 plus both datum crosses (±arm).
        v_lo = min(0.0, pA * 1000 - arm, pB * 1000 - arm)
        v_hi = max(0.0, pA * 1000 + arm, pB * 1000 + arm)

        vert_layout.append({
            "name": v["name"], "pick_L": pick_L,
            "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
            "cz": v["center_mm"][2], "xs": v["xsize_mm"], "ys": v["ysize_mm"],
            "uA": uA, "pA": pA, "uB": uB, "pB": pB,
            "left_rel": left_rel, "right_rel": right_rel, "v_lo": v_lo, "v_hi": v_hi,
        })

    datum_zero_y = image_zero = z0_x1 = z0_x2 = z0_y = 0.0
    if vert_layout:
        # Band 1 top edge: plans + their datum crosses (Datum B is top-right).
        band1_top = max(all_py_max, p2y + arm)

        # Band 2 centreline: where every section line sits (the section-plane
        # level).  Placed so the lowest datum-cross arm clears band 1 by the gap.
        global_v_lo  = min(e["v_lo"] for e in vert_layout)
        global_v_hi  = max(e["v_hi"] for e in vert_layout)
        datum_zero_y = band1_top + gap_plan - global_v_lo
        band2_top    = datum_zero_y + global_v_hi

        # Band 3 Z=0 level: images grow upward from here, Z0 Level line sits on it.
        global_img_lo = min(0.0, min(e["v_min"] * 1000 for e in vert_layout))
        image_zero    = band2_top + gap_plan - global_img_lo

        # Assign each column a horizontal anchor fp1_x, left-to-right, spaced by
        # the full column extent so neither images nor datum crosses overlap.
        x_cursor = all_px_min
        for e in vert_layout:
            e["fp1_x"] = x_cursor - e["left_rel"]
            x_cursor += (e["right_rel"] - e["left_rel"]) + gap_between

        # Z0 Level line spans all image columns plus a margin.
        img_left  = min(e["fp1_x"] + e["u_min"] * 1000 for e in vert_layout)
        img_right = max(e["fp1_x"] + e["u_max"] * 1000 for e in vert_layout)
        z0_x1 = img_left  - cross_offset
        z0_x2 = img_right + cross_offset
        z0_y  = image_zero

    # ── Assemble primitives in sections.json image order ─────────────────────
    elements: list[ElementLayout] = []
    vert_iter = iter(vert_layout)
    for item in images:
        is_plan = item["type"] == "plan"
        name = item["name"]
        base = _ident(name)
        fp   = str(Path(item["filepath"]).resolve())
        xs   = item["xsize_mm"]
        ys   = item["ysize_mm"]

        anchor_x = anchor_y = 0.0
        if is_plan:
            cx = item["center_mm"][0]
            cy = item["center_mm"][1]
            da_x, da_y = p1x, p1y
            db_x, db_y = p2x, p2y
            section_line = None
            p1_xy_mm = p2_xy_mm = None
        else:
            e     = next(vert_iter)   # same order as `verticals` == images order
            fp1_x = e["fp1_x"]
            # Band 3: image, anchored at the same fp1_x column as its datums.
            cx = fp1_x + (e["u_min"] + e["u_max"]) / 2 * 1000
            cy = image_zero + e["cz"]   # floor at Z=0 (image_zero), grows up
            # Band 2: the two datums are the SAME world points as the plan's
            # bbox-corner datums, rigidly transformed into this section's frame
            # (the rigid map lays u_hat -> +X, P1 at perp=0).  |A-B| equals the
            # plan pair AND the rotation encodes the exact angle that levels this
            # section, so a copied plan: Move A->A, Rotate around A B->B, lands
            # aligned.  The section line is the P1->P2 pick laid horizontal along
            # the band-2 centreline (datum_zero_y).
            da_x = fp1_x + e["uA"] * 1000
            da_y = datum_zero_y + e["pA"] * 1000
            db_x = fp1_x + e["uB"] * 1000
            db_y = datum_zero_y + e["pB"] * 1000
            section_line = LinePrim(
                name=base + "SectionLine", label=f"{name} Section Line",
                x1=fp1_x, y1=datum_zero_y,
                x2=fp1_x + e["pick_L"] * 1000, y2=datum_zero_y,
                z=_Z_FLAT_MM, color=(0.0, 0.0, 0.0), width=3.0,
            )
            anchor_x, anchor_y = fp1_x, image_zero
            p1_xy_mm = (item["p1_xy"][0] * 1000, item["p1_xy"][1] * 1000)
            p2_xy_mm = (item["p2_xy"][0] * 1000, item["p2_xy"][1] * 1000)

        elements.append(ElementLayout(
            name=name, kind=item["type"],
            image=ImagePlacement(
                name=base + "Image", label=f"{name} Image", filepath=fp,
                cx=cx, cy=cy, cz=_Z_FLAT_MM, xsize=xs, ysize=ys,
            ),
            datum_a=DatumCross(name=base + "DatumA", label=f"{name} Datum A",
                               cx=da_x, cy=da_y, cz=_Z_FLAT_MM),
            datum_b=DatumCross(name=base + "DatumB", label=f"{name} Datum B",
                               cx=db_x, cy=db_y, cz=_Z_FLAT_MM),
            section_line=section_line,
            anchor_x=anchor_x, anchor_y=anchor_y,
            p1_xy_mm=p1_xy_mm, p2_xy_mm=p2_xy_mm,
        ))

    z0_line = None
    if verticals:
        z0_line = LinePrim(name="Z0Line", label="Z0 Level",
                           x1=z0_x1, y1=z0_y, x2=z0_x2, y2=z0_y,
                           z=_Z_FLAT_MM + _Z_LINE_LIFT_MM)

    return Layout(project=proj_name, elements=elements, z0_line=z0_line,
                  arm=arm, cross_offset=cross_offset)


# ── Shared CAD-safe image sidecar (used by both dxf_export and freecad_macro) ──
#
# Two independent consumers used to each write their own near-identical
# downsampled copy of an oversized render: dxf_export.py's `_dxfview.png`
# (QCAD/LibreCAD's Qt image-decode allocation ceiling, ~128 MB) and
# freecad_macro.py's `_fcview.png` (the same byte ceiling PLUS an additional
# GPU-texture pixel-area ceiling, since Image::ImagePlane is Coin3D-textured,
# not QPainter-rasterized like the DXF consumers). In practice these two
# scales coincided constantly (any RGB render hits the byte ceiling before
# the pixel ceiling, so both consumers computed the identical target size)
# and produced two duplicate files.
#
# Using the STRICTER combined budget (`min(byte_scale, px_scale)`) for BOTH
# consumers and writing ONE shared `<stem>_cadview.png` sidecar is safe, not
# just simpler: a smaller-than-strictly-necessary image still comfortably
# fits under DXF's own (looser) byte budget, so DXF never receives anything
# it couldn't already display. This does not reintroduce the greyscale
# under-protection bug documented in freecad_macro.py's history (that bug was
# using the byte-only budget for the *pixel-sensitive* GPU consumer; here the
# pixel-aware budget is used for both, which can only be more conservative).
_CAD_DECODE_BUDGET = 96 * 1024 * 1024
_CAD_TEXTURE_PIXEL_BUDGET = 8000 * 8000


def _decoded_bytes(size: tuple[int, int], mode: str) -> int:
    """Estimate the decoded in-memory size a CAD/FreeCAD image loader will allocate."""
    w, h = size
    bpp = {"L": 1, "1": 1, "LA": 2}.get(mode, 4)  # else RGB/RGBA/P etc.: 4
    return w * h * bpp


def prepare_cad_image(filepath: str, warnings: list[str],
                      owner: str) -> tuple[str, tuple[int, int]] | None:
    """Path + pixel size of the image a CAD/FreeCAD-macro consumer should
    reference, downsampling into a shared sidecar when the render exceeds
    either budget above.

    Returns ``(filepath, size)`` unchanged when the image fits both budgets;
    writes (or reuses -- mtime-cached) a downsampled ``<stem>_cadview.png``
    sidecar next to it otherwise and returns that instead (the full-
    resolution PNG is never touched). Returns ``None`` if `filepath` is
    missing/unreadable -- callers differ on how to handle that (dxf_export
    falls back to the sections.json pixel size and still writes a reference;
    freecad_macro leaves an already-good ImagePlane alone and lets
    `_upsert_plane` report the problem at macro-execution time)."""
    src = Path(filepath)
    try:
        with Image.open(src) as im:
            size, mode = im.size, im.mode
    except OSError:
        return None
    w, h = size
    px = w * h
    byte_scale = min(1.0, (_CAD_DECODE_BUDGET / _decoded_bytes(size, mode)) ** 0.5)
    px_scale = min(1.0, (_CAD_TEXTURE_PIXEL_BUDGET / px) ** 0.5)
    scale = min(byte_scale, px_scale)
    if scale >= 1.0:
        return filepath, size
    new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
    sidecar = src.with_name(src.stem + "_cadview.png")
    if not sidecar.is_file() or sidecar.stat().st_mtime < src.stat().st_mtime:
        with Image.open(src) as im:
            im.resize(new_size, Image.Resampling.LANCZOS).save(sidecar)
    warnings.append(
        f"{owner}: {src.name} ({w}x{h}) exceeds what most CADs/FreeCAD can "
        f"reliably display — references a downsampled copy {sidecar.name} "
        f"({new_size[0]}x{new_size[1]}); the full-resolution PNG is unchanged."
    )
    return str(sidecar), new_size
