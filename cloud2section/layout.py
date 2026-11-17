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
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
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
    # Anchors to persist back into sections.json (top-level "layout" key) so
    # the next compute reuses them -- see the "Sticky anchors" note below.
    anchors: dict = field(default_factory=dict)


def load_layout(metadata_path: Path, persist: bool = False) -> Layout:
    """Read sections.json and compute the flat layout.

    With ``persist=True`` (every real CLI export path), the computed anchors
    (see the "Sticky anchors" note on `compute_layout`) are written back into
    the file's top-level ``"layout"`` key, so once a document has been built
    from this layout, later re-renders/exports can never move its content.
    Deleting that key from sections.json re-flows the whole sheet from
    scratch (the escape hatch for a layout that has accumulated gaps).
    """
    with open(metadata_path) as f:
        meta = json.load(f)
    layout = compute_layout(meta)
    if persist and meta.get("layout") != layout.anchors:
        meta["layout"] = layout.anchors
        try:
            with open(metadata_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
        except OSError:
            pass  # best-effort: an unwritable file only costs stickiness
    return layout


def compute_layout(meta: dict) -> Layout:
    """Compute absolute mm placements for every image/datum/line primitive.

    Sticky anchors: a re-rendered image routinely comes back with different
    extents (deeper slab, changed cell size, even sub-mm float drift), and a
    from-scratch layout derives its scale, band offsets and cumulative column
    positions from those extents — so a single re-render could shift content
    the user has already traced over in FreeCAD (real report: extending one
    section's depth moved its image so the Z0 line no longer crossed it at
    Z=0).  ``meta["layout"]`` therefore pins, the first time a layout is
    computed (and persisted -- see `load_layout`): the project ``scale``, the
    shared plan-datum corners (``plan_datums``), the two band zeros
    (``datum_zero_y`` / ``image_zero``) and each element's column anchor
    (``columns``, keyed ``"<kind>:<name>"``, with its right edge so later
    additions clear it).  Stored anchors always win over fresh computation;
    only elements without a stored column get placed — appended to the right
    of every existing column.  Columns of deleted elements are deliberately
    kept (the macro leaves their FreeCAD objects behind too, and a re-added
    same-name element gets its old spot back).  The world→sheet mapping is
    thus immutable once pinned; the tradeoff is that an image that grows may
    close the gap to its neighbour, and reordering elements no longer
    re-flows columns.  Delete the ``"layout"`` key to re-flow from scratch.
    A meta without the key computes exactly as before the key existed.
    """
    images    = meta["images"]
    anchors_in = meta.get("layout") if isinstance(meta.get("layout"), dict) else {}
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
    stored_scale = anchors_in.get("scale")
    if isinstance(stored_scale, (int, float)) and stored_scale > 0:
        scale = float(stored_scale)
    else:
        scale = max(char_size / _REF_SIZE_MM, _MIN_SCALE)

    cross_offset = _CROSS_OFFSET_MM * scale
    gap_between  = _GAP_BETWEEN_MM  * scale
    gap_plan     = _GAP_PLAN_MM     * scale
    arm          = _DATUM_ARM_MM    * scale

    # Shared datum positions for every plan group (outset scales with the
    # project).  Pinned once plans exist: the user's plan-to-section alignment
    # workflow snaps onto these crosses, so a later plan re-render (or an
    # added floor) growing the combined bbox must not move them.
    stored_pd = anchors_in.get("plan_datums")
    if (isinstance(stored_pd, list) and len(stored_pd) == 4
            and all(isinstance(v, (int, float)) for v in stored_pd)):
        p1x, p1y, p2x, p2y = (float(v) for v in stored_pd)
    else:
        stored_pd = None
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
            "name": v["name"], "kind": v["type"], "pick_L": pick_L,
            "u_min": u_min, "u_max": u_max, "v_min": v_min, "v_max": v_max,
            "cz": v["center_mm"][2], "xs": v["xsize_mm"], "ys": v["ysize_mm"],
            "uA": uA, "pA": pA, "uB": uB, "pB": pB,
            "left_rel": left_rel, "right_rel": right_rel, "v_lo": v_lo, "v_hi": v_hi,
        })

    datum_zero_y = image_zero = z0_x1 = z0_x2 = z0_y = 0.0
    stored_dzy = anchors_in.get("datum_zero_y")
    stored_iz  = anchors_in.get("image_zero")
    have_stored_bands = (isinstance(stored_dzy, (int, float))
                         and isinstance(stored_iz, (int, float)))
    if have_stored_bands:
        # Band zeros pinned by an earlier layout: the same real-world Z must
        # keep landing on the same sheet Y forever, whatever any image's
        # extents have since become.
        datum_zero_y = float(stored_dzy)
        image_zero   = float(stored_iz)
    elif vert_layout:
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

    if vert_layout:
        # Assign each column a horizontal anchor fp1_x.  Columns already
        # pinned in the stored anchors keep their exact position; only new
        # elements get placed, appended to the right of every existing column
        # (stored columns of since-deleted elements included -- their FreeCAD
        # objects are still in the user's document until deleted by hand).
        # With nothing stored this is the original left-to-right assignment,
        # spaced by the full column extent so nothing overlaps.
        stored_cols = anchors_in.get("columns")
        stored_cols = stored_cols if isinstance(stored_cols, dict) else {}
        present_keys = {f'{e["kind"]}:{e["name"]}' for e in vert_layout}
        new_elems = []
        rights = [float(c["right"]) for k, c in stored_cols.items()
                  if k not in present_keys and isinstance(c, dict)
                  and isinstance(c.get("right"), (int, float))]
        for e in vert_layout:
            c = stored_cols.get(f'{e["kind"]}:{e["name"]}')
            if isinstance(c, dict) and isinstance(c.get("x"), (int, float)):
                e["fp1_x"] = float(c["x"])
                rights.append(e["fp1_x"] + e["right_rel"])
            else:
                new_elems.append(e)
        x_cursor = (max(rights) + gap_between) if rights else all_px_min
        for e in new_elems:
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

    # ── Anchors to persist (the sticky values documented above) ──────────────
    # Plan datums / band zeros are only pinned once there is content to anchor
    # them to (real plans / real verticals) -- but once pinned they are always
    # carried forward, even through a state where that content is temporarily
    # absent, so nothing ever silently un-pins.
    anchors_out: dict = {"scale": scale}
    if stored_pd is not None or plans:
        anchors_out["plan_datums"] = [p1x, p1y, p2x, p2y]
    if have_stored_bands or vert_layout:
        anchors_out["datum_zero_y"] = datum_zero_y
        anchors_out["image_zero"]   = image_zero
    prev_cols = anchors_in.get("columns")
    prev_cols = prev_cols if isinstance(prev_cols, dict) else {}
    present_col_keys = {f'{e["kind"]}:{e["name"]}' for e in vert_layout}
    cols_out = {k: v for k, v in prev_cols.items()
                if k not in present_col_keys and isinstance(v, dict)}
    for e in vert_layout:
        cols_out[f'{e["kind"]}:{e["name"]}'] = {
            "x": e["fp1_x"], "right": e["fp1_x"] + e["right_rel"],
        }
    if cols_out:
        anchors_out["columns"] = cols_out

    return Layout(project=proj_name, elements=elements, z0_line=z0_line,
                  arm=arm, cross_offset=cross_offset, anchors=anchors_out)


# ── Lossless CAD tiling (used by dxf_export, freecad_macro and ifc_export) ───
#
# Two independent CAD-compatibility ceilings apply to every rendered PNG:
# a decoded-byte allocation ceiling (Qt-based CADs — QCAD, LibreCAD — refuse
# a raster image past ~128 MB decoded; FreeCAD's own Image::ImagePlane hits
# the same Qt image machinery) and a GPU-texture pixel-*area* ceiling
# (Image::ImagePlane is Coin3D-textured, ~8192x8192 px — independent of
# colour mode/bytes-per-pixel, so a greyscale render can sail past the byte
# budget while still exceeding this one). See `_decoded_bytes`.
#
# An oversized render is handled one of two ways. **Default (project
# `tile_big_png = false`, off): downsample it into a single shared
# `<stem>_cadview.png` sidecar** (BOX-resized, X-ray greys snapped back to
# the source's own levels -- `_downsample`, `_downsample_whole_tile`)
# — genuinely lossy: a facade traced at survey resolution loses that
# resolution the moment it crosses either budget — but it stays one object,
# faster to drag around a CAD viewport than many small ones. **Opt in
# (`tile_big_png = true`, GUI: Project settings > Settings tab, "Create
# tiles for PNG" checkbox): lossless tiling.** `compute_image_tiles` crops
# the full-resolution PNG (by pixel index, never resampled) into a grid of
# fixed 5x5 m real-world tiles and returns one placement per tile — a
# predictable, human-meaningful grid, not one sized to just clear the
# budget — each comfortably under both budgets at any cell_size in the
# GUI's normal 2-10 mm/px range. A tile that still exceeds a budget at the
# fixed 5 m size (only reachable with an unusually fine manual cell_size,
# e.g. sub-2mm in RGBA surface mode) is emitted anyway with a warning
# rather than further subdivided — the grid size is fixed by design.
# Real-world confirmed (user report): tiled PNGs display correctly and at
# full resolution in FreeCAD, QCAD and LibreCAD; the one accepted tradeoff
# is that dragging many small image objects around a CAD viewport is
# noticeably slower than dragging one big one — exactly why tiling is opt-in
# rather than the default.
#
# Both modes share the same oversized-detection budgets and the same
# `ImageTile`-shaped return value, so every consumer (macro/DXF/IFC) needs
# zero branching of its own — `compute_image_tiles`'s own `tile` argument
# (default `True` at the function level — only the project-level fallback in
# each exporter defaults to `False`, matching `tile_big_png`) is the single
# choke point.
_CAD_DECODE_BUDGET = 96 * 1024 * 1024
_CAD_TEXTURE_PIXEL_BUDGET = 8000 * 8000
_CAD_TILE_SIZE_MM = 5000.0


def _decoded_bytes(size: tuple[int, int], mode: str) -> int:
    """Estimate the decoded in-memory size a CAD/FreeCAD image loader will allocate."""
    w, h = size
    bpp = {"L": 1, "1": 1, "LA": 2}.get(mode, 4)  # else RGB/RGBA/P etc.: 4
    return w * h * bpp


def _fits_cad_budget(size: tuple[int, int], mode: str) -> bool:
    w, h = size
    if w <= 0 or h <= 0:
        return True
    return (_decoded_bytes(size, mode) <= _CAD_DECODE_BUDGET
            and w * h <= _CAD_TEXTURE_PIXEL_BUDGET)


@dataclass(frozen=True)
class ImageTile:
    """One image object to place for an element -- either the element's
    whole image (the common case: fits both CAD budgets, no cropping, same
    name/label/placement as its `ImagePlacement`) or one lossless crop of a
    fixed 5x5 m grid over an oversized render."""
    name: str
    label: str
    filepath: str
    cx: float
    cy: float
    cz: float
    xsize: float
    ysize: float
    px_w: int
    px_h: int


def _whole_tile(img: ImagePlacement, px: tuple[int, int]) -> ImageTile:
    return ImageTile(name=img.name, label=img.label, filepath=img.filepath,
                     cx=img.cx, cy=img.cy, cz=img.cz,
                     xsize=img.xsize, ysize=img.ysize, px_w=px[0], px_h=px[1])


def _sweep_stale_tiles(src: Path, keep: set[str]) -> None:
    """Delete any `<stem>_cadtile_r*_c*.png` sidecar for `src` not in `keep`
    -- a re-render that changes an element's tile count (a coarser
    cell_size, a resized slab, or dropping back under budget entirely) must
    not leave the previous grid's now-unwanted crops on disk forever."""
    for old in src.parent.glob(f"{src.stem}_cadtile_r*_c*.png"):
        if old.name not in keep:
            try:
                old.unlink()
            except OSError:
                pass


def _sweep_stale_cadview(src: Path) -> None:
    """Delete a leftover `<stem>_cadview.png` sidecar (the old downsample
    mode's file) when it isn't the current mode's output -- mirrors
    `_sweep_stale_tiles` for the other of the two mutually-exclusive
    oversized-image strategies, so toggling `tile_big_png` never leaves the
    previous mode's sidecar behind."""
    try:
        src.with_name(src.stem + "_cadview.png").unlink(missing_ok=True)
    except OSError:
        pass


# How a `_cadview` sidecar is downsampled, stamped into the PNG as a text
# chunk so a sidecar written by an older method is regenerated even when its
# mtime is newer than the source (the mtime cache alone would keep it forever).
_CADVIEW_METHOD = "box-snap-1"


def _cadview_method(path: Path) -> str | None:
    try:
        with Image.open(path) as im:
            return getattr(im, "text", {}).get("c2s-cadview")
    except OSError:
        return None


def _cadview_pnginfo():
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text("c2s-cadview", _CADVIEW_METHOD)
    return info


def _snap_to_levels(resized: np.ndarray, source: np.ndarray) -> np.ndarray:
    """Round every value of `resized` to the nearest value that actually
    occurs in `source`, per channel."""
    out = np.empty_like(resized)
    r3 = resized.reshape(resized.shape[0], resized.shape[1], -1)
    s3 = source.reshape(source.shape[0], source.shape[1], -1)
    o3 = out.reshape(r3.shape)
    for c in range(r3.shape[2]):
        levels = np.unique(s3[..., c]).astype(np.int16)
        vals = r3[..., c].astype(np.int16)
        if len(levels) == 1:
            o3[..., c] = levels[0]
            continue
        idx = np.clip(np.searchsorted(levels, vals), 1, len(levels) - 1)
        lo, hi = levels[idx - 1], levels[idx]
        o3[..., c] = np.where(vals - lo <= hi - vals, lo, hi)
    return out


def _downsample(im: Image.Image, new_size: tuple[int, int]) -> Image.Image:
    """Shrink a render for the `_cadview` sidecar.

    X-ray renders (`L`/`LA`) only use a few dozen grey levels in large flat
    areas -- that's what makes their PNG small. LANCZOS blended them into
    hundreds of in-between greys plus edge ringing, so the *smaller* sidecar
    came out ~40% *bigger* on disk than the full-resolution original (real
    report: 12 MB render -> 17 MB cadview). BOX (area average, no ringing)
    followed by snapping back to the source's own grey levels keeps the look
    and gives ~1/3 the size. Colour surface renders (RGB/RGBA) use the whole
    0-255 range per channel, so neither BOX nor snapping buys anything there
    (measured: 17.5 -> 17.0 MB) -- they keep the sharper LANCZOS."""
    if im.mode not in ("L", "LA"):
        return im.resize(new_size, Image.Resampling.LANCZOS)
    small = im.resize(new_size, Image.Resampling.BOX)
    snapped = _snap_to_levels(np.asarray(small), np.asarray(im))
    return Image.fromarray(snapped, im.mode)


def _downsample_whole_tile(img: ImagePlacement, src: Path, size: tuple[int, int],
                           mode: str, warnings: list[str]) -> ImageTile:
    """The old (pre-v0.33.0) oversized-image strategy: a single
    downsampled `<stem>_cadview.png` sidecar, mtime-cached like the tile
    crops. Genuinely lossy -- kept as the `tile_big_png = false` opt-out for
    projects that prefer fewer objects / faster CAD-viewport dragging over
    full resolution."""
    w, h = size
    byte_scale = min(1.0, (_CAD_DECODE_BUDGET / _decoded_bytes(size, mode)) ** 0.5)
    px_scale = min(1.0, (_CAD_TEXTURE_PIXEL_BUDGET / (w * h)) ** 0.5)
    scale = min(byte_scale, px_scale)
    new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
    sidecar = src.with_name(src.stem + "_cadview.png")
    if (not sidecar.is_file() or sidecar.stat().st_mtime < src.stat().st_mtime
            or _cadview_method(sidecar) != _CADVIEW_METHOD):
        with Image.open(src) as im:
            _downsample(im, new_size).save(sidecar, pnginfo=_cadview_pnginfo())
    warnings.append(
        f"{img.label}: {w}x{h} exceeds what most CADs/FreeCAD can "
        f"reliably display — references a downsampled copy {sidecar.name} "
        f"({new_size[0]}x{new_size[1]}); the full-resolution PNG is unchanged."
    )
    return ImageTile(name=img.name, label=img.label, filepath=str(sidecar),
                     cx=img.cx, cy=img.cy, cz=img.cz,
                     xsize=img.xsize, ysize=img.ysize,
                     px_w=new_size[0], px_h=new_size[1])


def images_needing_tiles(images: list[dict]) -> list[str]:
    """Names of the `sections.json` image entries that are too big for CAD
    (exceed a `_fits_cad_budget` budget) AND would actually be split by
    `tile_big_png` -- i.e. the ones that, with tiling off, get the lossy
    single `_cadview` downsample instead. An image already narrower than
    one 5 m tile on both axes is left out: tiling can't help it (see
    `compute_image_tiles`). Reads only each PNG's header (cheap); a missing/
    unreadable file is skipped. Used by the GUI to offer turning tiling on."""
    names: list[str] = []
    for entry in images:
        path = entry.get("filepath")
        if not path:
            continue
        try:
            with Image.open(path) as im:
                size, mode = im.size, im.mode
        except OSError:
            continue
        if _fits_cad_budget(size, mode):
            continue
        if (float(entry.get("xsize_mm", 0.0)) <= _CAD_TILE_SIZE_MM
                and float(entry.get("ysize_mm", 0.0)) <= _CAD_TILE_SIZE_MM):
            continue
        names.append(str(entry.get("name", Path(path).stem)))
    return names


def compute_image_tiles(img: ImagePlacement, warnings: list[str],
                        tile: bool = True) -> list[ImageTile]:
    """Tiles to place for one element's image (see the module note above).

    Returns a single-entry list -- identical to `img` itself, plus its real
    pixel size -- when the whole image already fits both CAD budgets (the
    common case) or when the source file is missing/unreadable (same
    contract the old `prepare_cad_image` used: pass the path through
    unchanged and let the caller's own missing-file handling report it --
    `_upsert_plane` for the macro at execution time, an explicit warning for
    DXF/IFC, which are one-shot snapshots).

    Otherwise, with `tile=True` (the project's `tile_big_png` setting,
    opt-in, default off): crops the source into a grid of
    `_CAD_TILE_SIZE_MM` (5 m) real-world tiles -- lossless (pixel-index crops via PIL, never
    resampled) -- writing `<stem>_cadtile_r{row}_c{col}.png` sidecars next to
    the source (mtime-cached). A tile that still exceeds a budget at the
    fixed 5 m size (only reachable with an unusually fine manual cell_size)
    is emitted anyway with its own warning -- the tile size is fixed by
    design, never auto-subdivided to chase the budget.

    With `tile=False`: falls back to `_downsample_whole_tile`, the old
    single lossy `<stem>_cadview.png` sidecar. Whichever mode isn't in use
    has its sidecar(s) swept, so toggling the setting never leaves the
    other mode's files behind.

    The tile grid is anchored to a lattice FIXED in world space (multiples
    of `_CAD_TILE_SIZE_MM` measured from world 0, not from this render's own
    image corner) -- see the real report that drove this: a re-render's
    content bounds routinely shift (a deeper slab captures more of the
    cloud, a coarser cell_size changes the raster size), which moves the
    image's own corner. Anchoring the grid to that drifting corner meant
    tile `R0C0` named "whatever is currently at the top-left" -- FreeCAD
    upserts a tile by that name in place, so the SAME object silently
    slid to show a DIFFERENT patch of the building on every re-render,
    orphaning any Draft geometry traced over it. Anchoring to a fixed
    lattice means tile `R7C3` always names the same 5x5 m patch of the
    world; a re-render only touches the tiles whose content actually
    changed. Trade-off: a render's bounds are essentially never lattice-
    aligned, so this can need one more row/column at an edge than the old
    corner-anchored grid did (which by construction never wasted a cell) --
    never more than that, since a tile is dropped by `_sweep_stale_tiles`
    the moment its crop is empty."""
    src = Path(img.filepath)
    try:
        with Image.open(src) as im:
            size, mode = im.size, im.mode
    except OSError:
        return [_whole_tile(img, (max(int(img.xsize), 1), max(int(img.ysize), 1)))]
    w, h = size
    if _fits_cad_budget(size, mode):
        _sweep_stale_tiles(src, set())    # was tiled before, no longer needed
        _sweep_stale_cadview(src)         # was downsampled before, no longer needed
        return [_whole_tile(img, size)]

    if not tile:
        _sweep_stale_tiles(src, set())    # not using the tile grid -- drop any old one
        return [_downsample_whole_tile(img, src, size, mode, warnings)]

    if img.xsize <= _CAD_TILE_SIZE_MM and img.ysize <= _CAD_TILE_SIZE_MM:
        # Already narrower than one 5 m tile on both axes -- tiling buys
        # nothing here (still oversized only because of an unusually fine
        # cell_size). Reference the original file unchanged, just warn.
        warnings.append(
            f"{img.label}: {w}x{h} exceeds what most CADs/FreeCAD can "
            f"reliably display, and is already smaller than one "
            f"{_CAD_TILE_SIZE_MM / 1000:.0f} m tile -- consider a coarser "
            "cell_size for this element."
        )
        _sweep_stale_tiles(src, set())    # no tiles used here either
        _sweep_stale_cadview(src)
        return [_whole_tile(img, size)]

    mm_per_px_x = img.xsize / w if w else 1.0
    mm_per_px_y = img.ysize / h if h else 1.0
    world_left = img.cx - img.xsize / 2
    world_right = img.cx + img.xsize / 2
    world_top = img.cy + img.ysize / 2   # PNG row 0 = world top (generate_xray's flipud)
    world_bottom = img.cy - img.ysize / 2

    col_lo = math.floor(world_left / _CAD_TILE_SIZE_MM)
    col_hi = math.ceil(world_right / _CAD_TILE_SIZE_MM)     # exclusive
    row_lo = math.floor(world_bottom / _CAD_TILE_SIZE_MM)
    row_hi = math.ceil(world_top / _CAD_TILE_SIZE_MM)       # exclusive -- row index
    # increases downward (toward smaller world Y), matching the row-number-
    # increases-toward-the-bottom convention row/col pixel indexing already used.

    tiles: list[ImageTile] = []
    with Image.open(src) as im:
        for row_lattice in range(row_hi - 1, row_lo - 1, -1):
            row = row_hi - 1 - row_lattice   # 0 at the world top, growing downward
            crop_top_w = min(world_top, (row_lattice + 1) * _CAD_TILE_SIZE_MM)
            crop_bottom_w = max(world_bottom, row_lattice * _CAD_TILE_SIZE_MM)
            top_px = max(0, min(h, round((world_top - crop_top_w) / mm_per_px_y)))
            bottom_px = max(0, min(h, round((world_top - crop_bottom_w) / mm_per_px_y)))
            crop_h = bottom_px - top_px
            if crop_h <= 0:
                continue
            for col_lattice in range(col_lo, col_hi):
                col = col_lattice - col_lo   # 0 at the world left, growing rightward
                crop_left_w = max(world_left, col_lattice * _CAD_TILE_SIZE_MM)
                crop_right_w = min(world_right, (col_lattice + 1) * _CAD_TILE_SIZE_MM)
                left_px = max(0, min(w, round((crop_left_w - world_left) / mm_per_px_x)))
                right_px = max(0, min(w, round((crop_right_w - world_left) / mm_per_px_x)))
                crop_w = right_px - left_px
                if crop_w <= 0:
                    continue
                tile_xsize = crop_w * mm_per_px_x
                tile_ysize = crop_h * mm_per_px_y
                tile_cx = world_left + (left_px + right_px) / 2 * mm_per_px_x
                tile_cy = world_top - (top_px + bottom_px) / 2 * mm_per_px_y
                # Sidecar/tile names key off the WORLD lattice index (stable
                # across re-renders), not the display row/col below.
                sidecar = src.with_name(
                    f"{src.stem}_cadtile_r{row_lattice}_c{col_lattice}.png")
                if not sidecar.is_file() or sidecar.stat().st_mtime < src.stat().st_mtime:
                    im.crop((left_px, top_px, right_px, bottom_px)).save(sidecar)
                if not _fits_cad_budget((crop_w, crop_h), mode):
                    warnings.append(
                        f"{img.label}: tile r{row_lattice}c{col_lattice} "
                        f"({crop_w}x{crop_h}) still exceeds what most "
                        "CADs/FreeCAD can reliably display even at the "
                        f"fixed {_CAD_TILE_SIZE_MM / 1000:.0f} m tile size -- "
                        "consider a coarser cell_size for this element."
                    )
                tiles.append(ImageTile(
                    name=f"{img.name}R{row_lattice}C{col_lattice}",
                    label=f"{img.label} ({row},{col})",
                    filepath=str(sidecar),
                    cx=tile_cx, cy=tile_cy, cz=img.cz,
                    xsize=tile_xsize, ysize=tile_ysize,
                    px_w=crop_w, px_h=crop_h,
                ))
    n_rows = row_hi - row_lo
    n_cols = col_hi - col_lo
    warnings.append(
        f"{img.label}: {w}x{h} exceeds what most CADs/FreeCAD can reliably "
        f"display -- split into {n_rows}x{n_cols} lossless "
        f"{_CAD_TILE_SIZE_MM / 1000:.0f} m tile(s) (<name>_cadtile_rX_cY.png); "
        "the full-resolution PNG is unchanged."
    )
    # A previous run's grid may have covered different lattice cells (deeper
    # slab, finer cell_size) -- drop whatever tiles the current grid no
    # longer needs.
    _sweep_stale_tiles(src, {Path(t.filepath).name for t in tiles})
    _sweep_stale_cadview(src)   # was downsampled before, no longer needed
    return tiles
