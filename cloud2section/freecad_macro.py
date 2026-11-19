"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images as
Image::ImagePlane objects inside a BIM (Arch) hierarchy, in a flat 2D drafting
layout at Z=-10cm.

BIM hierarchy
-------------
    Site
     └ Building (<project name>)
        ├ Plans     (group)
        │   └ <Level per plan>     : image + 2 datums
        ├ Facades   (group)
        │   └ <Level per facade>   : image + 2 datums + section line
        └ Sections  (group)
            └ <Level per section>  : image + 2 datums + section line

Each Level is an Arch ``BuildingPart``.  Double-clicking a Level activates it,
so any Draft/BIM geometry the user draws afterwards is filed inside that Level
automatically — this is the grouping benefit of the BIM workbench over Draft.
Plans are flagged as IFC "Building Storey"; facades/sections stay generic Levels.

The three intermediate groups (Plans / Facades / Sections) are plain
``App::DocumentObjectGroup`` containers, emitted only for the types present.

Flat layout (unchanged from the Draft version)
----------------------------------------------
All images are placed on the XY plane (top working plane) at Z=-100mm, in three
bands (top view, bottom -> top in Y):

Band 1 — Floor plans at their real-world XY centre, so the cloud origin (0,0)
maps to FreeCAD (0,0).  Multiple plans stack (toggle visibility).  Each plan
carries its two corner datums.

Band 2 — For every facade/section: its two datum crosses (the plan's corner
datums rigidly mapped into this element's frame) plus its section line (the
P1->P2 pick laid horizontal on a shared centreline = the section-plane level).

Band 3 — For every facade/section: the rendered image, sitting directly above
its band-2 column (same X), with floor (Z=0) at the bottom.  All images share
the same Z=0 level so the same Y is the same real-world height on every image.
A single black "Z0 Level" line marks Z=0 across the band.

Every Level contains one image (or, for an oversized render split into
lossless 5x5 m tiles -- see layout.compute_image_tiles -- a group of image
tiles instead) and two datum points (plans), plus a section line (facades/
sections).  A datum is a black cross (two 4 m lines through the centre) with
a single centre vertex as the snap target.  Because the mapping that lays a
section line horizontal is rigid, |A-B| is identical on the plan and on the
section, so the two datum pairs share separation and can be overlaid by
rotation.

Workflow — align a plan Level to a facade/section:
  1. Duplicate the plan Level (Ctrl+D).
  2. Draft Move: snap plan-copy "Datum A" onto the section's "Datum A".
  3. Draft Rotate around A: align plan-copy "Datum B" to the section's "Datum B".
  4. The plan copy lands exactly aligned to that section's plane.
"""

import math
import re
from pathlib import Path

# Layout math (band placement, scale, datum/section-line positions) lives in
# layout.py so the DXF/IFC exporters share it; the constants are re-exported
# here for back-compat. `compute_image_tiles`/`_decoded_bytes` (the shared
# CAD-safe image tiling, shared with dxf_export.py/ifc_export.py -- see
# layout.py's docstring for why a single stricter budget and lossless
# 5x5 m tiling is safe for every consumer, including the GPU-texture
# pixel-area ceiling noted below) are re-exported the same way.
from .layout import (          # noqa: F401  (re-exports)
    _Z_FLAT_MM, _Z_LINE_LIFT_MM, _CROSS_OFFSET_MM, _GAP_BETWEEN_MM, _GAP_PLAN_MM,
    _DATUM_ARM_MM, _REF_SIZE_MM, _MIN_SCALE, _CAD_DECODE_BUDGET, _CAD_TEXTURE_PIXEL_BUDGET,
    _CAD_TILE_SIZE_MM, _decoded_bytes, _ident, Layout, load_layout, compute_image_tiles,
)
from .project import (
    compute_drawing_numbers,
    lv95_to_wgs84,
    origin_text_lines,
    z0_altitude_text,
)
from .template_svg import derive_page_templates

# FreeCAD's Image workbench loads via the same Qt image machinery as QCAD/
# LibreCAD, hits a similar ~128 MB decoded-image allocation ceiling, AND
# Image::ImagePlane is ALSO GPU-textured (Coin3D/OpenInventor SoTexture2),
# which that byte budget alone cannot cover -- a real project (v0.26.2)
# showed two greyscale ("L" mode, 1 byte/px) plan renders at ~74 Mpx and
# ~80 Mpx (71-76 MB, comfortably under the byte budget) coming back as
# blank/white rectangles, while four other greyscale renders at 53-62 Mpx
# displayed fine: a clean split consistent with a **pixel-area** cap around
# 8192x8192 (a common `GL_MAX_TEXTURE_SIZE`), independent of color mode/
# bytes-per-pixel -- greyscale packs 4x the pixels of RGB into the same byte
# count, so it can sail past the byte budget while still exceeding the real
# GPU texture limit. This pixel check is ADDITIVE to the byte check, not a
# replacement for it -- see `layout.compute_image_tiles`, which now applies
# BOTH budgets for every consumer (DXF included: a tile sized to fit the
# stricter combined budget always fits DXF's own looser byte-only
# requirement too, so sharing the stricter budget never under-protects DXF
# the way a byte-only budget under-protected this GPU path).

# Print scale for every TechDraw page comes from proj.scale (one of
# project.SCALE_OPTIONS, GUI: Title Block info > Scale) -- fixed per project,
# not estimated per element. Trying to guess a good starting value from the
# raw image size before any view exists was more confusing than useful, so
# that estimation logic was removed in v0.15.1. This is the fallback used
# only when proj is None / proj.scale is unset (matches SCALE_OPTIONS[0]).
_DEFAULT_SCALE = "1:100"

# Printed line thickness for a plan's "To print" DraftView (TechDraw's own
# LineWidth property, mm) -- coarser at the larger 1:50 scale so lines don't
# read as too thin once actually plotted at that size.
_DRAFT_LINE_WIDTH_BY_SCALE = {"1:100": 0.05, "1:50": 0.1}
_DEFAULT_DRAFT_LINE_WIDTH = 0.05

# DrawViewDraft.X/Y (see `_upsert_draft_view`'s docstring): the print-area
# centre a fresh "To print" view is placed at, per project.PAPER_SIZE_OPTIONS.
# A3's entry is pinned to the exact historical constants (180.0, 150.0 --
# the second a deliberate round-up from the true centre 148.5) rather than
# recomputed, so no existing A3 project's already-placed print views shift
# by this change.
#
# A1's entry is NOT simply A3's formula rescaled -- ScanArc_Template_A1.svg
# is a structurally different layout from A3's (its title-block groups use
# an SVG `rotate(90, cx, cy)` + per-text `rotate(-90)` pair that composes to
# a pure translation, not an actual rotation; A3's equivalent groups carry
# no transform at all), so the two templates' title-block footprints aren't
# related by any clean scale factor. Manually composing those transforms
# for the A1 template's title-block text anchors and scale-bar/north-sign
# geometry places ALL of it within x ∈ [~655, ~811] mm of the 841mm-wide
# page (worked from ScanArc_Template_A1.svg's raw `<g>`/`<text>` coordinates
# -- see git history around this comment for the arithmetic) -- i.e. the
# title block occupies roughly the rightmost quarter of the sheet, not a
# fixed-width strip along the very edge. X=390.5 (comfortably left of 655,
# ~264mm of clearance) and Y=297.0 (page's vertical centre; the title
# content's y-extent, ~314-564mm, doesn't reach far enough up-page to
# matter given that X clearance) were chosen from that computed footprint.
# Still NOT visually verified against a real FreeCAD TechDraw render --
# this was worked out from raw SVG coordinates, not a rasterized page, and
# doesn't account for actual glyph widths (only text anchors) -- check
# title-block clearance on a real A1 print page and adjust here if the
# drawn content overlaps it.
_DRAFT_VIEW_XY_BY_PAPER_SIZE = {"A3": (180.0, 150.0), "A1": (390.5, 297.0)}
_DEFAULT_DRAFT_VIEW_XY = _DRAFT_VIEW_XY_BY_PAPER_SIZE["A3"]
# DrawViewDraft.FontSize prints Draft texts at an em size of FontSize/2 mm on
# paper (measured on FreeCAD 1.1.1 via offscreen exportPageAsSvg: FontSize=10
# emits SVG font-size 500 model units x the 0.1 view transform = 5.0 mm em;
# the /2 comes from Draft's own get_svg "fontsize/scale/2"). The view's
# FontSize governs EVERY Draft text in the view uniformly -- each text
# object's own ViewObject.FontSize is ignored on the page (only FontName /
# Justification are read; verified in Draft/draftfunctions/svg.py). 5.0
# prints at 2.5 mm em text on paper (user request).
_DRAFT_FONT_SIZE = 5.0
# DrawViewDraft.LineSpacing is the baseline-to-baseline distance of a
# multi-line Draft text in mm ON PAPER, scale-independent (measured
# empirically: setting LineSpacing to N results in lines exactly N mm apart
# in the exported page SVG). It is the ONLY spacing knob that reaches the
# page: both the Draft preferences' LineSpacing and each text object's own
# ViewObject.LineSpacing are ignored by the view (verified -- byte-identical
# export after changing either). Its FreeCAD default of 1.0 (= 1 mm) made
# every multi-line text's lines overlap at any legible font size. 3.0 (user
# request) is still 1.2 x the 2.5 mm em above, the same normal typographic
# single-spacing ratio as before.
_DRAFT_LINE_SPACING = 3.0

# Standard Draft::Layer set created once, up front, in every generated macro
# -- ready-made containers the user files their own traced content into as
# they draw (FreeCAD's own "Move to layer" tree action; "Annotations" is the
# same kind of empty user layer, for text/dimension content rather than
# linework), plus a "Datum" layer cloud2section auto-assigns its own
# reference geometry to (datum crosses, section lines, the Z0 Level line,
# and a floor plan's own section tick-marks/letter-tags) -- these carry no
# drawing-style meaning of their own, so they're grouped by identity rather
# than by line width/style.
def _rgb01(hexcode: str) -> tuple[float, float, float]:
    return tuple(round(int(hexcode[i:i + 2], 16) / 255, 6) for i in (0, 2, 4))


_LINE_BLACK_RGB = _rgb01("000000")
_LINE_GREY_RGB = _rgb01("C0C0C0")

# (label, line_color, line_width, draw_style) -- order is the order they're
# created in the generated macro (cosmetic: tree/creation order only).
_STANDARD_LAYERS = [
    ("Datum",       _LINE_BLACK_RGB, 2.0, "Solid"),
    ("Line-dashed", _LINE_BLACK_RGB, 2.0, "Dashed"),
    ("Line-thin",   _LINE_BLACK_RGB, 2.0, "Solid"),
    ("Line-thick",  _LINE_BLACK_RGB, 6.0, "Solid"),
    ("Line-grey",   _LINE_GREY_RGB,  2.0, "Solid"),
    ("Annotations", _LINE_BLACK_RGB, 2.0, "Solid"),
]

# Generated-macro local variable name holding each standard layer object,
# referenced wherever cloud2section's own reference geometry (datum crosses,
# section lines, Z0 Level line, section tick-marks/letter-tags) is created,
# to file it straight onto "Datum".
_LAYER_VARS = {
    "Datum":       "_layer_datum",
    "Line-dashed": "_layer_dashed",
    "Line-thin":   "_layer_thin",
    "Line-thick":  "_layer_thick",
    "Line-grey":   "_layer_grey",
    "Annotations": "_layer_annotations",
}

# Section-line markers on a floor plan's "To print" layout (see "Section-line
# markers on floor plans" below): a short 1 m stub at each end of a
# section's P1->P2 pick (not the full line -- that would run across the whole
# plan), tagged with that section's letter (e.g. "A") near the tick's outer
# end, offset toward the side the section faces (perpendicular to the tick)
# with a small pull back in along the tick toward the other end. A name with
# no trailing "<letter> - <letter>" gets the tick marks but no letter tag.
# Facades never get any of this (only sections cut through a plan in a way
# worth calling out on it).
#
# _SECTION_TAG_PERP_MM / _SECTION_TAG_INWARD_MM were fit (not guessed) from a
# real project: a user manually nudged an earlier version's auto-placed tags
# to their preferred final position in FreeCAD, and that .FCStd's raw
# Placement values were read back and compared against each tag's own tick
# endpoint. Across 6 tags (3 sections x 2 ends) the perpendicular component
# (toward the section's facing side, same axis/sign as the canvas direction
# triangle) averaged ~160 mm; a smaller, consistent pull back along the tick
# toward its *other* end averaged ~80-110 mm -- i.e. the tag sits a little
# inside the tick's own span, not beyond its outer tip. Both are averages
# over hand-placed (not measured) positions, so treat them as a good
# starting point, not a guarantee of an exact match -- see CLAUDE.md for the
# per-point spread this was fit from, and for the follow-up rounds that
# raised _INWARD (80 -> 110 -> 140 -> 170) and _HALFWIDTH (added at 70, then
# -> 140 -> 210) against further visual feedback on the same real project.
_SECTION_TICK_LEN_MM = 1000.0
_SECTION_TAG_PERP_MM = 160.0
_SECTION_TAG_INWARD_MM = 170.0
# Draft::Text grows left-to-right from its (default, unmodified) insertion
# point. When the perpendicular offset above places that point to the *left*
# of the tick (perp_hat's X component negative), the glyph then grows back
# toward the tick, eating into the clearance _SECTION_TAG_PERP_MM was meant
# to provide -- reported as a tag reading "too close to the line" on that
# specific side while the opposite side (perp_hat pointing right, glyph
# growing further away) looked fine. _SECTION_TAG_HALFWIDTH_MM is added as
# extra clearance only in that case (see _section_marker_lines) -- roughly
# half a single capital letter's advance width at the printed size (fit at
# 210 for the old 4 mm print em, scaled with the font to today's 3.53 mm).
_SECTION_TAG_HALFWIDTH_MM = 185.0
# Draft::Text likewise grows *upward* from that insertion point -- the
# baseline sits at the placement point (verified on the exported page SVG:
# the <text> element's y=0 is the baseline, glyphs extend up-page). When the
# perpendicular offset points DOWN (perp_hat's Y component negative) the
# glyph body climbs back up over the tick line -- reported as "A - A labels
# too high, should sit below the line" on a real plan whose Schnitt A - A
# faces south. _SECTION_TAG_DROP_MM is the letter's cap height at the
# printed size in model mm at 1:100 (3.53 mm print em -> 353 mm model em,
# cap ~0.7 em), subtracted from Y only in that case, so the glyph TOP ends
# up ~_SECTION_TAG_PERP_MM below the line -- mirroring the clearance an
# upward-facing tag already gets.
_SECTION_TAG_DROP_MM = 250.0
# 3D-view text size, BIM annotation-scale convention: a Draft::Text displays
# at FontSize x ViewObject.ScaleMultiplier (Draft's view_text.py), and the
# Draft/BIM statusbar scale widget makes every NEW text object pick up
# ScaleMultiplier = the annotation-scale denominator (1:100 -> 100) from the
# session's DefaultAnnoScaleMultiplier preference. So FontSize stays the
# PRINT-size em -- 3.5 mm = 0.35 cm = 10 pt, what the BIM annotation-scale
# feature itself assigns -- and _upsert_text sets ScaleMultiplier explicitly
# from proj.scale's denominator (display height at 1:100 = 350 mm, unchanged).
# An earlier version baked the full 350 mm display height into FontSize and
# left ScaleMultiplier at whatever the user's session injected at creation:
# in a session with annotation scale already 1:100 the tags rendered
# 350 mm x 100 = 35 m tall (real report: "text labels are huge after macro
# import ... 35 cm instead of 0.35 cm"). The printed size is governed
# entirely by DrawViewDraft.FontSize (see _DRAFT_FONT_SIZE), which ignores
# both of these per-object values.
_SECTION_TAG_FONT_MM = 3.5
_SECTION_LETTER_RE = re.compile(r"([A-Za-z])\s*-\s*\1\s*$")

# LV95 origin annotation next to each plan's north symbol (project origin =
# FreeCAD (0,0) on every plan). The symbol fits a 500x500 mm box around the
# origin; the text's first-line insertion point sits east of it, lines
# flowing downward (Draft::Text multiline convention). Same empirical-fit
# convention as the section-tag constants above — nudge these on visual
# feedback rather than adding correction terms.
_ORIGIN_TEXT_X_MM = 400.0
_ORIGIN_TEXT_Y_MM = 250.0
# Altitude annotation above the Z0 Level line, at its left end: baseline
# lift above the line (glyphs grow upward from the baseline).
_Z0_TEXT_LIFT_MM = 150.0
# Annotation em: half the section-tag size (user request) — 1.75 mm print
# em = 5 pt, 175 mm displayed at 1:100. Passed as tag_h to _upsert_text for
# the origin/Z0 texts only; letter tags keep the full 3.5 mm em.
_ANNOTATION_FONT_MM = _SECTION_TAG_FONT_MM / 2


def _section_letter(name: str) -> str | None:
    """The trailing "A" of a "... A - A"-style element name, or None if the
    name doesn't end that way (see _SECTION_LETTER_RE)."""
    m = _SECTION_LETTER_RE.search(name.strip())
    return m.group(1) if m else None


def _section_marker_lines(
    plan, elements, toprint_var: str, include_section: dict[str, bool]
) -> list[str]:
    """Code lines that mark, on one floor plan's "To print" content, where
    every PRINTED section's cut crosses it (facades are excluded -- only a
    section actually cuts through a plan in a way worth calling out on it):
    a 1 m tick at each end of that element's real-world P1->P2 pick (not the
    full line -- it would run across the whole plan) plus, when the name
    ends "... A - A"-style, that letter tagged in line with the tick, just
    beyond its outer end (the true pick point) -- not offset to either side.
    Recomputed fresh from the current element name every macro run, so a
    renamed section's letter (or its disappearance) is always up to date.

    `include_section` (name -> include_layout) gates this per section: one
    whose own "Include layout" is off gets its marks actively REMOVED (not
    just skipped) -- otherwise unchecking a section after a plan has already
    been printed would leave its tick/label marks stranded on that plan
    forever, since nothing else ever revisits them. A plan shows the marks
    for a section it's unrelated to (e.g. on a different storey) too --
    deliberate, since a cut can run through more than one floor.

    Ticks/tags sit above the plan's own opaque image plane in Z (same
    `_Z_LINE_LIFT_MM` trick as the shared Z0 Level line) -- otherwise, unlike
    the Band-2 datums/section lines (which never overlap an image), these
    markers are drawn directly on top of the plan image itself and would
    render hidden underneath it.
    """
    out: list[str] = []
    plan_base = _ident(plan.name)
    z = _Z_FLAT_MM + _Z_LINE_LIFT_MM
    for el in elements:
        if el.kind != "section" or el.p1_xy_mm is None:
            continue
        sec_base = _ident(el.name)
        if not include_section.get(el.name, False):
            out.append(f"_remove_obj({repr(plan_base + sec_base + 'TickP1')})")
            out.append(f"_remove_obj({repr(plan_base + sec_base + 'TickP2')})")
            out.append(f"_remove_by_key({repr(plan_base + sec_base + 'LabelP1')})")
            out.append(f"_remove_by_key({repr(plan_base + sec_base + 'LabelP2')})")
            continue
        x1, y1 = el.p1_xy_mm
        x2, y2 = el.p2_xy_mm
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        # Facing direction = -n_hat. geometry.define_vertical_plane's n_hat =
        # (u_hat[1], -u_hat[0]) is the outward/camera (+w) side; a section is
        # actually looking the other way (see CLAUDE.md "Facade vs section:
        # which side is w_front?" -- same -n convention the canvas direction
        # triangle uses). Confirmed against the real project this offset was
        # fit from: this axis and sign matched the user's own accepted tag
        # placement at all 3 sections tested.
        fx, fy = -uy, ux
        t1x = x1 + ux * _SECTION_TICK_LEN_MM
        t1y = y1 + uy * _SECTION_TICK_LEN_MM
        t2x = x2 - ux * _SECTION_TICK_LEN_MM
        t2y = y2 - uy * _SECTION_TICK_LEN_MM
        out.append(
            f"_nest({toprint_var}, _upsert_line("
            f"{repr(plan_base + sec_base + 'TickP1')}, {repr(el.name + ' Section Tick P1')}, "
            f"{x1:.3f}, {y1:.3f}, {t1x:.3f}, {t1y:.3f}, {z:.1f}))"
        )
        out.append(
            f"_assign_layer({_LAYER_VARS['Datum']}, "
            f"_get_obj({repr(plan_base + sec_base + 'TickP1')}))"
        )
        out.append(
            f"_nest({toprint_var}, _upsert_line("
            f"{repr(plan_base + sec_base + 'TickP2')}, {repr(el.name + ' Section Tick P2')}, "
            f"{x2:.3f}, {y2:.3f}, {t2x:.3f}, {t2y:.3f}, {z:.1f}))"
        )
        out.append(
            f"_assign_layer({_LAYER_VARS['Datum']}, "
            f"_get_obj({repr(plan_base + sec_base + 'TickP2')}))"
        )
        letter = _section_letter(el.name)
        if letter is not None:
            # Perpendicular offset toward the facing side (_SECTION_TAG_PERP_MM),
            # plus a small pull back in along the tick toward the *other* end
            # (_SECTION_TAG_INWARD_MM) -- both fit from a real user-corrected
            # example, see the constants' own comment above.
            l1x = x1 + ux * _SECTION_TAG_INWARD_MM + fx * _SECTION_TAG_PERP_MM
            l1y = y1 + uy * _SECTION_TAG_INWARD_MM + fy * _SECTION_TAG_PERP_MM
            l2x = x2 - ux * _SECTION_TAG_INWARD_MM + fx * _SECTION_TAG_PERP_MM
            l2y = y2 - uy * _SECTION_TAG_INWARD_MM + fy * _SECTION_TAG_PERP_MM
            # Extra clearance when the glyph's left-to-right growth would
            # otherwise eat back into the perpendicular gap (see
            # _SECTION_TAG_HALFWIDTH_MM's own comment) -- only when this
            # section's perp_hat points left (fx < 0); a right-pointing
            # perp_hat already grows further away and needs no help.
            if fx < 0:
                l1x -= _SECTION_TAG_HALFWIDTH_MM
                l2x -= _SECTION_TAG_HALFWIDTH_MM
            # Same correction vertically: the glyph grows upward from its
            # insertion point, so a downward-facing offset needs the baseline
            # dropped by the letter's height for the glyph body to actually
            # sit below the line (see _SECTION_TAG_DROP_MM's comment).
            if fy < 0:
                l1y -= _SECTION_TAG_DROP_MM
                l2y -= _SECTION_TAG_DROP_MM
            out.append(
                f"_nest({toprint_var}, _upsert_text("
                f"{repr(plan_base + sec_base + 'LabelP1')}, {repr(el.name + ' Label P1')}, "
                f"{repr(letter)}, {l1x:.3f}, {l1y:.3f}, {z:.1f}))"
            )
            out.append(
                f"_assign_layer({_LAYER_VARS['Datum']}, "
                f"_find_by_key_any({repr(plan_base + sec_base + 'LabelP1')}))"
            )
            out.append(
                f"_nest({toprint_var}, _upsert_text("
                f"{repr(plan_base + sec_base + 'LabelP2')}, {repr(el.name + ' Label P2')}, "
                f"{repr(letter)}, {l2x:.3f}, {l2y:.3f}, {z:.1f}))"
            )
            out.append(
                f"_assign_layer({_LAYER_VARS['Datum']}, "
                f"_find_by_key_any({repr(plan_base + sec_base + 'LabelP2')}))"
            )
    return out


def _scale_denominator(scale: str) -> int:
    """Parse "1:N" -> N (the DraftView's numeric Scale is 1/N). Falls back to
    the project default's denominator if the string is somehow malformed."""
    try:
        return int(scale.split(":")[1])
    except (IndexError, ValueError):
        return int(_DEFAULT_SCALE.split(":")[1])






_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD BIM import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Builds a BIM (Arch) hierarchy:
#   Site
#    └ Building (<project>)
#       ├ Plans      (group) → one Level per plan      (image + datum object)
#       ├ Facades    (group) → one Level per facade    (image + datum object
#       └ Sections   (group) → one Level per section    incl. section line)
#
# Each Level is an Arch BuildingPart: double-click it to activate, then draw —
# your Draft/BIM lines land inside that Level automatically.
#
# Layout is unchanged from the Draft version: every image is flat on XY at
# Z=-100 mm, in three bands (plans / datums+section-lines / images), with the
# same real-world height on the same Y across all facades and sections.
# A black "Z0 Level" line marks Z=0 across the image band.
#
# Align a plan Level to a facade/section (datum crosses share |A-B|):
#   1. Duplicate the plan Level.  2. Draft Move: snap its Datum A -> section Datum A.
#   3. Draft Rotate around A: align Datum B -> section Datum B.

import json
import os
import Part
import Draft
import FreeCAD
try:
    import FreeCADGui
except ImportError:                           # headless (freecadcmd)
    FreeCADGui = None

try:
    import Arch
except Exception as exc:                      # pragma: no cover - runs in FreeCAD
    Arch = None
    FreeCAD.Console.PrintError(
        "[cloud2section] Arch/BIM workbench not available: %s\\n"
        "  Enable the BIM workbench, then re-run this macro.\\n" % exc)

doc = FreeCAD.activeDocument()
if doc is None:
    doc = FreeCAD.newDocument("Sections")
# Fit the view only on the first run into a fresh (empty) document -- a
# re-run updates objects in place and must keep the user's zoom/position.
_fit_view = not doc.Objects


class _Progress:
    """Progress dialog so FreeCAD doesn't look frozen while the macro loads
    big images. Updates once per element (loading one huge PNG texture still
    blocks the event loop -- that's FreeCAD's image plane, not this macro).
    No cancel button: the macro is idempotent, so aborting buys nothing a
    re-run wouldn't redo anyway. No-op headless (freecadcmd) or without a
    Qt binding."""

    def __init__(self, total):
        self._dlg = None
        self._i = 0
        if not (getattr(FreeCAD, "GuiUp", False) and FreeCADGui is not None):
            return
        widgets = None
        for modname in ("PySide6.QtWidgets", "PySide2.QtWidgets", "PySide.QtGui"):
            try:
                widgets = __import__(modname, fromlist=["QProgressDialog"])
                break
            except ImportError:
                continue
        if widgets is None:
            return
        try:
            dlg = widgets.QProgressDialog(
                "Preparing…", "", 0, total, FreeCADGui.getMainWindow())
            dlg.setCancelButton(None)
            dlg.setWindowTitle("cloud2section: import")
            dlg.setMinimumDuration(0)
            dlg.setAutoClose(False)
            dlg.setAutoReset(False)
            dlg.setValue(0)
            self._widgets = widgets
            self._dlg = dlg
        except Exception:
            self._dlg = None

    def step(self, text):
        self._i += 1
        if self._dlg is None:
            return
        try:
            self._dlg.setLabelText(text)
            self._dlg.setValue(self._i)
            self._widgets.QApplication.processEvents()
        except Exception:
            pass

    def close(self):
        if self._dlg is None:
            return
        try:
            self._dlg.close()
        except Exception:
            pass


def _get_obj(name):
    """doc.getObject(), tolerant of FreeCAD's silent renaming of internal
    Names that start with a digit: addObject("Part::Feature", "1OGDatum")
    (element "1. OG") actually stores the object as "_1OGDatum", so a plain
    getObject with the requested name finds nothing and every macro re-run
    would create a duplicate instead of updating in place. The mangling is
    deterministic (a single "_" prefix), so falling back to it keeps the
    upserts idempotent -- including for documents that already carry the
    mangled names from earlier runs."""
    obj = doc.getObject(name)
    if obj is None and name and name[0].isdigit():
        obj = doc.getObject("_" + name)
    return obj


def _find_by_key(key):
    """An existing Arch container (Site/Building/Level) tagged with this stable
    cloud2section identity key (C2SKey), if any. Arch objects carry an IfcType
    property; images/datums/lines do not — so a Level never collides with
    same-named geometry placed inside it. Keying off C2SKey (not Label) means
    a Level's displayed Label can carry a plan number that shifts on reorder
    without losing track of the object -- Arch.makeSite/makeBuilding/
    makeBuildingPart don't accept a controllable internal object Name, so
    Label was the only other option and would silently duplicate objects
    (orphaning any user content filed inside the old one) every time a
    numbered label changed."""
    for o in doc.Objects:
        if getattr(o, "C2SKey", None) == key and hasattr(o, "IfcType"):
            return o
    return None


def _find_by_label(label):
    """Migration fallback: match by exact Label, the lookup method used before
    C2SKey existed. Only consulted when no object has adopted `key` yet, so a
    document built by an older macro version is adopted in place (its C2SKey
    is then set) instead of duplicated."""
    for o in doc.Objects:
        if getattr(o, "Label", None) == label and hasattr(o, "IfcType"):
            return o
    return None


def _find_by_key_any(key):
    """Like _find_by_key, but for non-Arch objects (e.g. Draft::Text section
    tags) that carry no IfcType -- matches purely on the C2SKey custom
    property. Draft.make_text/Draft.make_wire don't accept a controllable
    internal object Name either, same problem _find_by_key solves for
    Arch.makeSite/makeBuilding/makeBuildingPart."""
    for o in doc.Objects:
        if getattr(o, "C2SKey", None) == key:
            return o
    return None


def _adopt_key(obj, key):
    if "C2SKey" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "C2SKey", "cloud2section",
                         "Stable identity for idempotent macro re-runs -- do not edit.")
    obj.C2SKey = key


def _set_str_props(obj, values):
    """Set a batch of string metadata onto an object, preferring whatever
    property with that name already exists (e.g. Arch::Site's native Address/
    PostalCode/City, Arch::Building's native BuildingName) and only creating a
    new custom cloud2section-namespaced property when nothing already fits.
    Write-only decoration either way: cloud2section is still the source of
    truth, values are stamped from Python at generation time and never read
    back -- this just makes them inspectable in FreeCAD's own property editor,
    using the standard IFC/Arch field when one exists instead of a duplicate."""
    for pname, pval in values.items():
        if pname not in obj.PropertiesList:
            obj.addProperty("App::PropertyString", pname, "cloud2section",
                             "cloud2section metadata (reference only).")
        try:
            setattr(obj, pname, pval or "")
        except Exception:
            pass


def _upsert_site(label, info):
    key = "Site"
    obj = _find_by_key(key) or _find_by_label(label)
    if obj is None and Arch is not None:
        obj = Arch.makeSite()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        _set_str_props(obj, info)
    return obj


def _upsert_building(label, legacy_label, info):
    key = "Building"
    obj = _find_by_key(key) or _find_by_label(label) or _find_by_label(legacy_label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuilding()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        _set_str_props(obj, info)
    return obj


def _upsert_level(key, label, legacy_label, storey=False, plan_number=None, plan_name=""):
    """Arch BuildingPart used as a grouping/drawing container (a BIM Level).
    Returns (obj, created) -- created is True only the first time this Level's
    key is seen, so callers can seed once-only content without resurrecting it
    after the user deletes it."""
    obj = _find_by_key(key)
    created = obj is None
    if obj is None:
        obj = _find_by_label(label) or _find_by_label(legacy_label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuildingPart()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        if storey:
            try:
                obj.IfcType = "Building Storey"
            except Exception:
                pass
        _set_str_props(obj, {"PlanName": plan_name})
        if "PlanNumber" not in obj.PropertiesList:
            obj.addProperty("App::PropertyInteger", "PlanNumber", "cloud2section",
                             "cloud2section metadata (reference only).")
        try:
            obj.PlanNumber = plan_number or 0
        except Exception:
            pass
    return obj, created


def _upsert_group(name, label):
    obj = _get_obj(name)
    if obj is None:
        obj = doc.addObject("App::DocumentObjectGroup", name)
    obj.Label = label
    return obj


_PATH_REMAP_FILE = os.path.join(
    os.path.expanduser("~"), ".config", "cloud2section", "path_remap.json")

_path_remap_rules = None   # cached on first use, per macro run


def _load_path_remap():
    """Machine-local file-path substitution rules, read once per macro run
    from ~/.config/cloud2section/path_remap.json -- NOT part of the project,
    so the same generated macro can resolve its embedded absolute paths
    (element images, and the print-page title-block template SVG -- see
    _resolve_path's callers) correctly on a machine where the project folder
    is reached under a different root than the one baked in at generation
    time (e.g. a server share at the office vs. a Syncthing copy or an
    external drive elsewhere -- or the same machine after the project folder
    was renamed/moved). Missing/unreadable/malformed file -> no rules, same
    behaviour as before this existed. Format: a JSON list of {"from": "<old
    prefix>", "to": "<new prefix>"} objects, tried in order -- put more
    specific rules (e.g. one project whose folder name differs beyond the
    mount root) before more general ones."""
    global _path_remap_rules
    if _path_remap_rules is None:
        rules = []
        try:
            with open(_PATH_REMAP_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for rule in data:
                frm, to = rule.get("from"), rule.get("to")
                if frm and to:
                    rules.append((frm, to))
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        _path_remap_rules = rules
    return _path_remap_rules


def _resolve_path(filepath):
    """`filepath` unchanged if it already exists; otherwise the first
    path_remap prefix substitution (see _load_path_remap) whose result exists
    on disk. Falls back to the original (still-missing) path when no rule
    applies, so callers' existing missing-file handling is unaffected when
    path_remap.json is absent or none of its rules match. Used for both
    element image paths (_upsert_plane) and the print-page title-block
    template path (_upsert_page)."""
    if os.path.isfile(filepath):
        return filepath
    for frm, to in _load_path_remap():
        if filepath.startswith(frm):
            candidate = to + filepath[len(frm):]
            if os.path.isfile(candidate):
                return candidate
    return filepath


def _upsert_plane(name, label, filepath, cx_mm, cy_mm, cz_mm,
                  xsize_mm, ysize_mm, alpha_deg=0.0):
    filepath = _resolve_path(filepath)
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = _get_obj(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
    obj.Label     = label
    obj.ImageFile = filepath
    obj.XSize     = xsize_mm
    obj.YSize     = ysize_mm
    rot = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), alpha_deg)
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(cx_mm, cy_mm, cz_mm), rot)
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.Transparency = 0
            obj.ViewObject.Selectable   = False
        except Exception:
            pass
    return obj


def _expected_names(tiles):
    """Internal Names a set of tile tuples should resolve to, including the
    "_"-mangled form for any whose requested name starts with a digit (see
    _get_obj) -- used to tell a stale leftover tile apart from a current one
    without re-deriving FreeCAD's own mangling rule at every call site."""
    names = set()
    for t in tiles:
        n = t[0]
        names.add(n)
        if n and n[0].isdigit():
            names.add("_" + n)
    return names


def _upsert_image_tiles(base_name, base_label, tiles):
    """Get-or-create the image object(s) for one element and return the
    single thing the caller should file into that element's Level.

    `tiles` is the list `layout.compute_image_tiles` computed at generation
    time: a single tuple named `base_name` for the common untiled case (an
    Image::ImagePlane exactly as before this feature existed), or several
    tuples (an oversized render split into fixed 5x5 m lossless tiles) filed
    into a new `<base_name>Tiles` group instead.

    Idempotent both ways, including when a re-run's tile count differs from
    the previous run's (an element's extent or cell_size can change which
    side of the CAD budget it falls on): switching from tiled back to
    untiled removes the leftover tile group; switching from untiled to tiled
    removes the leftover single image; a shrinking tile grid removes exactly
    the tiles the new grid no longer needs. Never touches anything but its
    own images -- the group holds nothing the user files there themselves."""
    if len(tiles) == 1 and tiles[0][0] == base_name:
        group = _get_obj(base_name + "Tiles")
        if group is not None:
            for child in list(getattr(group, "Group", [])):
                try:
                    doc.removeObject(child.Name)
                except Exception:
                    pass
            try:
                doc.removeObject(group.Name)
            except Exception:
                pass
        return _upsert_plane(*tiles[0])

    _remove_obj(base_name)   # leftover untiled image from an earlier run
    group = _get_obj(base_name + "Tiles")
    if group is None:
        group = doc.addObject("App::DocumentObjectGroup", base_name + "Tiles")
    group.Label = base_label
    expected = _expected_names(tiles)
    for child in list(getattr(group, "Group", [])):
        if child.Name not in expected:
            try:
                doc.removeObject(child.Name)
            except Exception:
                pass
    for t in tiles:
        _nest(group, _upsert_plane(*t))
    return group


def _upsert_line(name, label, x1, y1, x2, y2, cz_mm,
                 color=(0.0, 0.0, 0.0), width=2.0):
    """Coloured line between two XY positions."""
    obj = _get_obj(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeLine(
        FreeCAD.Vector(x1, y1, cz_mm),
        FreeCAD.Vector(x2, y2, cz_mm))
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor = color
            obj.ViewObject.LineWidth = width
        except Exception:
            pass
    return obj


def _upsert_text(key, label, text, x, y, z, tag_h={tag_h}, tag_mult={tag_mult}):
    """Get-or-create a Draft::Text letter tag, keyed by C2SKey (Draft.make_text
    doesn't accept a controllable internal object Name, same reason
    _upsert_site/_upsert_building/_upsert_level use C2SKey instead of Name).
    Used for the section-line letter tags placed on a floor plan's "To print"
    content -- TechDraw::DrawViewDraft renders Draft::Text specially (its
    FontSize property controls the printed size), unlike plain Part shapes.

    tag_h is the PRINT-size em (10 pt = 3.5 mm, BIM annotation-scale
    convention); tag_mult is ViewObject.ScaleMultiplier, the annotation-scale
    denominator that blows it up to 3D-view size. It MUST be set explicitly:
    Draft.make_text seeds it from the session's own annotation-scale
    preference (DefaultAnnoScaleMultiplier), so leaving it alone made the
    tags render 100x too big when the importing session already had a 1:100
    annotation scale active.

    Placement is exactly (x, y, z) -- no Justification override, no
    compensating shift. An earlier version tried both (Justification='Center'
    plus dropping y by half the text height) to correct for Draft::Text's
    default bottom-left anchor, but a real .FCStd where a user had manually
    corrected this version's auto-placed tags to their preferred final
    position showed no Justification property on those objects at all -- the
    default anchor, used as-is, is what the accepted result was built from.
    _SECTION_TAG_PERP_MM/_SECTION_TAG_INWARD_MM (see their definition) already
    account for that anchor, fit directly from that same file."""
    text_lines = list(text) if isinstance(text, (list, tuple)) else [text]
    obj = _find_by_key_any(key)
    if obj is None:
        # Positional/keyword name for the placement point has drifted across
        # FreeCAD versions (e.g. a "point" kwarg some builds reject outright
        # with a TypeError) -- sidestep that entirely by creating at the
        # default origin and setting Placement ourselves right after, the
        # same statement the update branch below already uses.
        obj = Draft.make_text(text_lines)
        _adopt_key(obj, key)
    obj.Text = text_lines
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(x, y, z), FreeCAD.Rotation())
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.FontSize = tag_h
            obj.ViewObject.ScaleMultiplier = tag_mult
        except Exception:
            pass
    return obj


def _north_symbol(z_mm, north_deg):
    """North arrow at the project origin (0, 0): a ring around a snappable
    centre vertex plus a needle, fitting a 500x500 mm box. The centre vertex
    marks the rotation point for orienting a duplicated plan Level to true
    north (Draft Rotate around it until the needle points up); the needle
    points at true north. north_deg is degrees CLOCKWISE from project +Y
    (the Title block dialog's Site angle); Shape.rotate is CCW-positive
    about +Z, hence the sign flip."""
    o = FreeCAD.Vector(0.0, 0.0, z_mm)
    shapes = [
        Part.makeCircle(100.0, o),
        Part.makeLine(FreeCAD.Vector(0.0, -250.0, z_mm), FreeCAD.Vector(0.0, 250.0, z_mm)),
        Part.makeLine(FreeCAD.Vector(0.0, 250.0, z_mm), FreeCAD.Vector(-70.0, 150.0, z_mm)),
        Part.makeLine(FreeCAD.Vector(0.0, 250.0, z_mm), FreeCAD.Vector(70.0, 150.0, z_mm)),
        Part.Vertex(o),
    ]
    if north_deg % 360.0 != 0.0:
        for sh in shapes:
            sh.rotate(o, FreeCAD.Vector(0, 0, 1), -north_deg)
    return shapes


def _upsert_datum_pair(name, label, ax_mm, ay_mm, bx_mm, by_mm, cz_mm, arm_mm={datum_r},
                       north_deg=None, section_line=None):
    """Both datum crosses (Datum A + Datum B) as ONE object -- two black crosses
    (each one horizontal + one vertical line through its centre), each with its
    own centre vertex as an independently snappable point. Each line is
    2*arm_mm long. Snap to a centre via endpoint snap (its vertex) or the
    lines' intersection. Kept as two full crosses (not just two points) so the
    Move-A/Rotate-B alignment workflow and the |A-B| separation guarantee are
    unaffected by merging what used to be two separate objects.

    north_deg (plans only, never None there) additionally bakes a north
    symbol at the project origin into the same compound -- lifted one notch
    above the opaque plan image (same trick as the Z0 Level line), since the
    origin usually lies ON the plan.

    section_line (facades/sections only) is an (x1, y1, x2, y2) tuple baking
    the element's section line -- the P1->P2 pick laid horizontal on the
    band-2 centreline -- into the same compound, so each facade/section Level
    holds ONE reference object (image aside), same as a plan. Its endpoints
    are independently snappable vertices, like the cross centres."""
    def _cross(cx, cy):
        c = FreeCAD.Vector(cx, cy, cz_mm)
        hx = FreeCAD.Vector(arm_mm, 0, 0)
        vy = FreeCAD.Vector(0, arm_mm, 0)
        return [Part.makeLine(c.sub(hx), c.add(hx)),
                Part.makeLine(c.sub(vy), c.add(vy)),
                Part.Vertex(c)]
    shapes = _cross(ax_mm, ay_mm) + _cross(bx_mm, by_mm)
    if north_deg is not None:
        shapes += _north_symbol(cz_mm + {z_lift}, north_deg)
    if section_line is not None:
        p1 = FreeCAD.Vector(section_line[0], section_line[1], cz_mm)
        p2 = FreeCAD.Vector(section_line[2], section_line[3], cz_mm)
        shapes += [Part.makeLine(p1, p2), Part.Vertex(p1), Part.Vertex(p2)]
    obj = _get_obj(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    _adopt_key(obj, name)   # lets _prune_stale_datums recognise this object later
    obj.Shape = Part.Compound(shapes)
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor  = (0.0, 0.0, 0.0)
            obj.ViewObject.LineWidth  = 2.0
            obj.ViewObject.PointColor = (0.0, 0.0, 0.0)
            obj.ViewObject.PointSize  = 6.0
        except Exception:
            pass
    return obj


def _draft_type(obj):
    """Every Draft workbench scripted object (Layer, Text...) has
    TypeId == "App::FeaturePython" -- the real Draft-level type only exists
    as obj.Proxy.Type, set in the object's own __init__ and restored on
    reload -- there is no other way to tell a Layer apart from any other
    scripted object by TypeId alone."""
    return getattr(getattr(obj, "Proxy", None), "Type", None)


def _find_layer(label):
    for o in doc.Objects:
        if _draft_type(o) == "Layer" and o.Label == label:
            return o
    return None


def _upsert_layer(label, line_color=(0.0, 0.0, 0.0), line_width=2.0, draw_style="Solid"):
    """Get-or-create a Draft::Layer by Label. Draft.make_layer has no
    controllable internal object Name (same limitation _upsert_site/
    _upsert_building/_upsert_level work around with C2SKey) -- but layer
    Labels here are fixed constants, never renumbered like a Level's, so a
    plain Label lookup is safe and simpler than the C2SKey idiom."""
    obj = _find_layer(label)
    if obj is not None:
        return obj
    make_layer = getattr(Draft, "make_layer", None) or getattr(Draft, "makeLayer", None)
    if make_layer is None:
        FreeCAD.Console.PrintError(
            "[cloud2section] This FreeCAD's Draft workbench has no "
            "make_layer()/makeLayer() -- skipping layer '%s'.\\n" % label)
        return None
    return make_layer(name=label, line_color=line_color, line_width=line_width,
                      draw_style=draw_style)


def _assign_layer(layer, obj):
    """File `obj` into `layer` (Draft::Layer.Proxy.addObject) -- idempotent,
    and automatically removes obj from whatever other layer it was on."""
    if layer is None or obj is None:
        return
    try:
        layer.Proxy.addObject(layer, obj)
    except Exception:
        pass


def _upsert_page(name, label, template_path, editable_texts):
    """Get-or-create a TechDraw page bound to an SVG title-block template,
    refreshing its editable text fields (see freecad:editable in the SVG).
    Starts with no Views -- the user assembles the actual drawing by hand."""
    template_path = _resolve_path(template_path)
    tmpl_name = name + "Template"
    tmpl = _get_obj(tmpl_name)
    if tmpl is None:
        tmpl = doc.addObject("TechDraw::DrawSVGTemplate", tmpl_name)
    tmpl.Template = template_path
    tmpl.Label = label + " Template"
    page = _get_obj(name)
    if page is None:
        page = doc.addObject("TechDraw::DrawPage", name)
    page.Template = tmpl
    page.Label = label
    try:
        current = dict(tmpl.EditableTexts)
        current.update(editable_texts)
        tmpl.EditableTexts = current
    except Exception as exc:
        FreeCAD.Console.PrintError(
            f"[cloud2section] Could not set template fields on {label}: {exc}\\n")
    return page


def _upsert_draft_view(name, page, source_group, scale, line_width):
    """Live view of the element's (initially empty) "To print" group on its
    TechDraw page, at the default print scale. The user's own hand-drafted
    content, filed into that group afterward, then shows up on the page
    without any further setup.

    Source is a SINGLE App::PropertyLink (not a list) -- passing [source_group]
    here previously raised a silently-swallowed TypeError, which is why Scale
    and page.addView() (both after it in the same try) never ran either: the
    view object was created but left with Source empty and off the page,
    stranded at the document root instead of nested under it.

    X/Y are absolute page coordinates from the page's bottom-left corner (an
    A3-landscape TechDraw page is 420x297 mm; A1 is 841x594 mm) -- NOT
    page-centre-relative, as an earlier version (X=-30.0) incorrectly
    assumed; that put the view's centre almost exactly on the page's *left
    edge* instead of 3 cm left of page centre, since -30 is barely off X=0.
    The X/Y values substituted in below come from
    `_DRAFT_VIEW_XY_BY_PAPER_SIZE` (see its own comment) -- for A3, X=180.0
    is page-centre (210) minus 3 cm, leaving room for the ~6 cm title block
    on the page's right edge; Y=150.0 is (deliberately rounded from) the
    page's vertical centre (148.5), which the title block doesn't affect.

    X/Y are set AFTER page.addView(view), not before -- page.addView() on a
    freshly created view re-centres it on the page itself (TechDraw's own
    auto-placement for a view with no prior position), which was silently
    clobbering whatever X/Y had just been assigned. That's why an explicit
    X=180.0 was still showing up at the page's true centre (21 cm, i.e.
    exactly half the 420 mm page width) instead of 18 cm: addView's own
    auto-centre was the last write, not this function's.

    The view is ALWAYS removed and re-added to the page: a page paints its
    Views in list order (verified empirically -- exportPageAsSvg and the
    on-screen scene both follow it, and there is no stacking property on
    FreeCAD 1.1's views), and re-adding appends to the end of that list, so
    this view is painted on top of anything else on the page.

    LineWidth/FontSize are set in their own try -- kept separate from the
    Source/Scale/addView try above so a property glitch here can never again
    skip that essential wiring (the exact failure mode of the Source-as-list
    bug this docstring already warns about)."""
    view = _get_obj(name)
    try:
        if view is None:
            view = doc.addObject("TechDraw::DrawViewDraft", name)
        view.Source = source_group
        view.Scale = scale
        if page is not None:
            if view in getattr(page, "Views", []):
                page.removeView(view)
            page.addView(view)
        view.X = {draft_view_x}
        view.Y = {draft_view_y}
    except Exception as exc:
        FreeCAD.Console.PrintError(
            f"[cloud2section] Could not add print view {name}: {exc}\\n")
    try:
        view.LineWidth = line_width
        view.FontSize = {font_size}
        view.LineSpacing = {line_spacing}
    except Exception:
        pass
    return view


def _remove_obj(name):
    """Delete a legacy object by internal Name if it exists (cleanup of
    objects older macro versions created and this version no longer emits,
    e.g. the per-page background image views and Print Frames)."""
    obj = _get_obj(name)
    if obj is None:
        return
    try:
        doc.removeObject(obj.Name)
    except Exception:
        pass


def _remove_by_key(key):
    """Delete a C2SKey-tagged object (e.g. a Draft::Text annotation whose
    source project field was unset since the last run — the annotation must
    disappear with it, same idempotent-update contract as everything else)."""
    obj = _find_by_key_any(key)
    if obj is None:
        return
    try:
        doc.removeObject(obj.Name)
    except Exception:
        pass


def _prune_stale_datums(current_keys):
    """Remove any element Datum compound (see _upsert_datum_pair) whose
    C2SKey is not among `current_keys` (any iterable) -- the base+'Datum'
    key of every facade/section/plan in THIS run.

    Renaming or deleting an element in the project changes/removes its key,
    but nothing else ever revisits the OLD key's object -- _get_obj/
    _upsert_datum_pair only ever look up and update the CURRENT key, so the
    old Datum was silently orphaned forever, accumulating one stale cross
    per rename across repeated re-imports (reported as "Datum elements
    getting multiplied"). Safe to auto-remove: a Datum is pure
    cloud2section-owned reference geometry (a plain Part::Feature, never a
    group) that nothing else ever files content into, unlike its Level --
    an orphaned Level is deliberately left alone since it may hold the
    user's own traced Draft/BIM work (see the C2SKey-rename gap in
    docs/known-issues.md).

    A Datum from a document built by an OLDER macro (before this function,
    and the _adopt_key call in _upsert_datum_pair, existed) never got a
    C2SKey stamped on it at all -- and once its element is gone, nothing
    ever visits it again to adopt one retroactively. For those, fall back
    to a Name-based match instead: a Datum's Name is always exactly its
    key (see _upsert_datum_pair/_get_obj), digit-mangled with a leading
    "_" the same way _get_obj undoes it -- so any un-tagged Part::Feature
    whose Name, unmangled, ends with 'Datum' and isn't in `current_keys` is
    a legacy orphan too. This is the exact scenario reported as "Datum
    elements getting multiplied" on a project whose macro predates this
    fix: every rename before upgrading left one, all still nameless-keyed,
    all invisible to the C2SKey check above."""
    current_keys = set(current_keys)
    for obj in list(doc.Objects):
        key = getattr(obj, "C2SKey", None)
        if key:
            stale = key.endswith("Datum") and key not in current_keys
        else:
            name = obj.Name[1:] if obj.Name.startswith("_") else obj.Name
            stale = (obj.TypeId == "Part::Feature" and name.endswith("Datum")
                      and name not in current_keys)
        if stale:
            try:
                doc.removeObject(obj.Name)
            except Exception:
                pass


def _nest(parent, *children):
    """File children into a group-like parent (Site / Building / group / Level)."""
    if parent is None:
        return
    for c in children:
        if c is None:
            continue
        try:
            if c not in parent.Group:
                parent.addObject(c)
        except Exception:
            try:
                Arch.addComponents(c, parent)
            except Exception:
                pass

'''

_MACRO_FOOTER = '''\

_progress.step('Finalizing (recompute)…')
doc.recompute()
_progress.close()
if _fit_view and FreeCAD.GuiUp and FreeCADGui is not None:
    try:
        FreeCADGui.activeDocument().activeView().viewTop()
        FreeCADGui.SendMsgToActiveView("ViewFit")
    except Exception:
        pass
FreeCAD.Console.PrintMessage(
    "[cloud2section] Done — {n} image(s) loaded into Site > Building.\\n"
    "  Plans / Facades / Sections groups, each holding Level objects (BuildingParts).\\n"
    "  Double-click a Level to activate it, then draw — your lines land inside it.\\n"
    "  Z0 Level line = Z=0 across the image band.\\n"
    "  Align plan to section: duplicate plan Level -> Move Datum A -> Rotate Datum B.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path, proj=None,
                   persist_anchors: bool = False) -> list[str]:
    """Read sections.json and write a FreeCAD BIM macro to macro_path.

    Returns any oversized-image tiling warnings (see `layout.compute_image_tiles`).
    `proj` (a `project.Project`), if given and has `page_template` set, adds a
    TechDraw print page + an empty "To print" group per element. In that case
    two per-kind template variants (north sign only on plan pages, rotated by
    `north_deg`; only the matching scale bar anywhere) are derived into the
    sections folder and the pages reference those instead of the source SVG
    (see `template_svg.derive_page_templates`).

    `persist_anchors=True` (the CLI's real call sites) pins the computed
    layout anchors back into sections.json so later re-renders/exports keep
    every already-placed object exactly where it is (see
    `layout.compute_layout`); the default leaves the file untouched (tests
    run against read-only fixtures).
    """
    layout = load_layout(metadata_path, persist=persist_anchors)
    warnings: list[str] = []
    template_variants = None
    if proj is not None and getattr(proj, "page_template", None):
        variant_paths, tpl_warnings = derive_page_templates(
            Path(proj.page_template),
            Path(metadata_path).parent,
            getattr(proj, "scale", None) or _DEFAULT_SCALE,
            float(getattr(proj, "north_deg", 0.0) or 0.0),
        )
        warnings.extend(tpl_warnings)
        template_variants = {k: str(p) for k, p in variant_paths.items()}
    macro_path.write_text(
        render_macro(layout, warnings, proj, template_variants), encoding="utf-8"
    )
    return warnings


def _split_postal_city(project_town: str) -> tuple[str, str]:
    """Split a "8000 Zürich"-style project_town string into (postal_code,
    city) for Arch::Site's native PostalCode/City properties. The leading
    whitespace-delimited token is the postal code ONLY if it contains a
    digit (a real postal code always does); otherwise the whole string is
    just a city name with no code ("Beta town" must not split into postal
    code "Beta" + city "town") and goes entirely into city."""
    parts = project_town.strip().split(None, 1)
    if len(parts) == 2 and any(ch.isdigit() for ch in parts[0]):
        return parts[0], parts[1]
    return "", project_town.strip()


def render_macro(
    layout: Layout,
    warnings: list[str] | None = None,
    proj=None,
    template_variants: dict[str, str] | None = None,
) -> str:
    """Emit the macro text for a computed Layout (pure string builder).

    Appends any oversized-image tiling notices to `warnings` if given (see
    `layout.compute_image_tiles`) -- the macro then references the lossless
    tile crops instead of the whole-image PNG for that element.

    `proj`, if given and has a truthy `page_template`, additionally emits (per
    element with `include_layout=True`) a TechDraw page bound to that SVG
    template with its title-block fields filled from `proj` + the element's
    own name, plus an empty "To print" group + a live DraftView of it, for the
    user's own hand-drafted content. `proj=None` (the default) leaves the
    per-element output byte-identical to before this feature existed.

    `template_variants` ({"plan": path, "other": path}, from
    `template_svg.derive_page_templates` -- normally supplied by
    `generate_macro`) selects a per-kind template file for each page; when
    absent, every page shares `proj.page_template` unchanged.
    """
    if warnings is None:
        warnings = []
    page_template = str(proj.page_template) if proj and proj.page_template else None
    tile_big_png = bool(getattr(proj, "tile_big_png", False)) if proj is not None else False

    # Drawing numbers (100+/200+/300+) and per-element include_layout, looked
    # up by name -- ElementLayout itself carries no such flag, so this reads
    # straight from the Project's own facade/section/plan lists, whose order
    # is the tree-view order. Only computed when there's a template to print
    # onto at all (an unset page_template makes numbering moot).
    if page_template and proj:
        # compute_drawing_numbers also assigns a 900+ filename-only number to
        # excluded elements (see cli.py); render_macro must only ever surface
        # the include_layout=True half below -- gated per-element via
        # include_by_name, not by filtering this dict itself.
        numbers = compute_drawing_numbers(proj)
        include_by_name = {
            "plan":    {p.name: p.include_layout for p in proj.plans},
            "facade":  {f.name: f.include_layout for f in proj.facades},
            "section": {s.name: s.include_layout for s in proj.sections},
        }
        # Per-element title-block "Building" field -- read from the TOML
        # definitions (like include_layout), not sections.json, so editing it
        # takes effect on `export macro` without a re-render.
        building_by_name = {
            "plan":    {p.name: getattr(p, "building", "") for p in proj.plans},
            "facade":  {f.name: getattr(f, "building", "") for f in proj.facades},
            "section": {s.name: getattr(s, "building", "") for s in proj.sections},
        }
        # Bare display name per element: `name` is the unique identity and
        # may carry a "<building> " prefix when two elements share a name
        # (project.qualified_names) -- the page's big plan-name field prints
        # the name as the user typed it, the Building field carries the rest.
        title_by_name = {
            "plan":    {p.name: getattr(p, "title", "") for p in proj.plans},
            "facade":  {f.name: getattr(f, "title", "") for f in proj.facades},
            "section": {s.name: getattr(s, "title", "") for s in proj.sections},
        }
        scale = getattr(proj, "scale", None) or _DEFAULT_SCALE
    else:
        title_by_name = {"plan": {}, "facade": {}, "section": {}}
        numbers = {"plan": {}, "facade": {}, "section": {}}
        include_by_name = {"plan": {}, "facade": {}, "section": {}}
        building_by_name = {"plan": {}, "facade": {}, "section": {}}
        scale = _DEFAULT_SCALE
    scale_denom = _scale_denominator(scale)
    line_width  = _DRAFT_LINE_WIDTH_BY_SCALE.get(scale, _DEFAULT_DRAFT_LINE_WIDTH)
    paper_size  = (getattr(proj, "paper_size", None) or "A3") if proj is not None else "A3"
    draft_view_x, draft_view_y = _DRAFT_VIEW_XY_BY_PAPER_SIZE.get(paper_size, _DEFAULT_DRAFT_VIEW_XY)

    # LV95 origin / Z0 altitude annotations (shared formatting with
    # dxf_export via project.py; empty/None when the Site fields are unset).
    origin_lines_txt = origin_text_lines(proj) if proj is not None else []
    z0_text = z0_altitude_text(proj) if proj is not None else None

    header = (
        _MACRO_HEADER
        .replace("{datum_r}", f"{layout.arm:.1f}")
        .replace("{tag_h}", f"{_SECTION_TAG_FONT_MM:.1f}")
        .replace("{tag_mult}", f"{scale_denom}")
        .replace("{font_size}", f"{_DRAFT_FONT_SIZE:.2f}")
        .replace("{line_spacing}", f"{_DRAFT_LINE_SPACING:.2f}")
        .replace("{z_lift}", f"{_Z_LINE_LIFT_MM:.1f}")
        .replace("{draft_view_x}", f"{draft_view_x:.1f}")
        .replace("{draft_view_y}", f"{draft_view_y:.1f}")
    )
    lines  = [header]

    # One step per element plus the setup step here and the footer's final
    # recompute step -- the dialog reaches 100% exactly when the macro ends.
    lines.append(f"_progress = _Progress({len(layout.elements) + 2})")
    lines.append("_progress.step('Site / Building / layers…')")
    lines.append("")

    # ── BIM hierarchy: Site > Building > type groups ──────────────────────────
    postal_code, city = _split_postal_city(proj.project_town if proj else "")
    site_info = {
        "Address":    proj.project_street if proj else "",
        "PostalCode": postal_code,
        "City":       city,
    }
    # LV95 origin coordinates: reference-only string props, same write-only
    # decoration policy as the Building metadata (never read back).
    origin_e = getattr(proj, "origin_e", None) if proj else None
    origin_n = getattr(proj, "origin_n", None) if proj else None
    if origin_e is not None:
        site_info["OriginE"] = f"{origin_e:.3f}"
    if origin_n is not None:
        site_info["OriginN"] = f"{origin_n:.3f}"
    lines.append("# ── Site > Building")
    lines.append(f"_site = _upsert_site('Site', {site_info!r})")
    # Native numeric Site properties, emitted only when the project sets them
    # (a proj=None run stays byte-identical to the pinned goldens). Each in
    # its own try/except: a missing property on an exotic FreeCAD build must
    # not skip the rest of the hierarchy.
    origin_elevation = getattr(proj, "origin_elevation", None) if proj else None
    if origin_elevation is not None:
        lines.append("try:")
        lines.append(f"    _site.Elevation = {origin_elevation * 1000.0!r}  # mm")
        lines.append("except Exception:")
        lines.append("    pass")
    if origin_e is not None and origin_n is not None:
        # Site's native Latitude/Longitude are WGS84 decimal degrees --
        # converted host-side from the LV95 origin (swisstopo approximation).
        lat, lon = lv95_to_wgs84(origin_e, origin_n)
        lines.append("try:")
        lines.append(f"    _site.Latitude = {lat:.6f}")
        lines.append(f"    _site.Longitude = {lon:.6f}")
        lines.append("except Exception:")
        lines.append("    pass")
    north_deg = float(getattr(proj, "north_deg", 0.0) or 0.0) if proj else 0.0
    if north_deg % 360.0 != 0.0:
        # north_deg is degrees CLOCKWISE from project +Y (see project.py).
        lines.append("try:")
        lines.append(f"    _site.Declination = {north_deg!r}")
        lines.append("except Exception:")
        lines.append("    pass")
    building_label = (proj.project_code if proj and proj.project_code else layout.project)
    building_info = {
        "ProjectCode":   proj.project_code if proj else "",
        "ProjectTitle":  proj.project_title if proj else "",
        # Always blank (v0.67.2): a point cloud can hold several buildings,
        # so the building is named per element only (its `building`, on its
        # print page). Written explicitly so a re-run also clears a value an
        # older macro version put there from the removed project-level
        # `building_name`.
        "BuildingName":  "",
        "OwnerLabel":    proj.owner_label if proj else "",
        "OwnerName":     proj.owner_name if proj else "",
        "OwnerAddress1": proj.owner_address1 if proj else "",
        "OwnerAddress2": proj.owner_address2 if proj else "",
        "PlanType":      proj.plan_type if proj else "",
        "DrawnBy":       proj.drawn_by if proj else "",
        "DrawnDate":     proj.drawn_date if proj else "",
    }
    lines.append(
        f"_building = _upsert_building({repr(building_label)}, {repr(layout.project)}, "
        f"{building_info!r})"
    )
    lines.append("_nest(_site, _building)")
    lines.append("")

    lines.append("# ── Standard drawing layers (ready to file traced content into)")
    for label, color, width, style in _STANDARD_LAYERS:
        var = _LAYER_VARS[label]
        lines.append(f"{var} = _upsert_layer({label!r}, {color!r}, {width!r}, {style!r})")
    lines.append("")

    # Plans / Facades / Sections groups under the Building; each Level (one per
    # image) is filed under the group matching its type. Only emit folders present.
    # Labels carry a "10"/"20"/"30" prefix (mirroring the 100/200/300 per-
    # element drawing-number ranges) purely so they sort Plans-Facades-
    # Sections in FreeCAD's own alphabetically-sorted "Add to group"
    # menu/dropdown -- plain names would sort Facades-Plans-Sections instead.
    _FOLDERS = {
        "plan":    ("FolderPlans",    "10 Plans",    "_folder_plans"),
        "facade":  ("FolderFacades",  "20 Facades",  "_folder_facades"),
        "section": ("FolderSections", "30 Sections", "_folder_sections"),
    }
    present_types = {el.kind for el in layout.elements}
    lines.append("# ── Type groups under the Building (Plans / Facades / Sections)")
    for t in ("plan", "facade", "section"):
        if t in present_types:
            gname, glabel, gvar = _FOLDERS[t]
            lines.append(f"{gvar} = _upsert_group({repr(gname)}, {repr(glabel)})")
            lines.append(f"_nest(_building, {gvar})")
    lines.append("")

    # A single "Layout" group holds every element's Page (+ its Template and
    # DraftView, both auto-claimed as tree children of the Page) -- Pages no
    # longer nest inside their element's Level. Created here so `_layout` is
    # available to the per-element loop below, but only actually filed under
    # the Building at the very end (after Z0Line), so it sits at the bottom
    # of Building's children regardless of when its content was added.
    if page_template:
        lines.append("_layout = _upsert_group('Layout', 'Layout')")
        lines.append("")

    for el_index, el in enumerate(layout.elements, 1):
        img, da, db, sl = el.image, el.datum_a, el.datum_b, el.section_line
        base = _ident(el.name)
        include_layout = include_by_name[el.kind].get(el.name, False)
        # Only the include_layout=True half of `numbers` is a layout number
        # -- an excluded element's 900+ filename number must never appear in
        # its Level label or PlanNr field (see compute_drawing_numbers).
        number = numbers[el.kind].get(el.name) if include_layout else None
        level_label = f"{number} {el.name}" if number is not None else el.name
        title = title_by_name[el.kind].get(el.name) or el.name

        lines.append(f"# ── {el.name}")
        lines.append(
            f"_progress.step({repr(f'{el.name} ({el_index}/{len(layout.elements)})…')})"
        )
        # The Level (BuildingPart) is the per-element container the user draws
        # into. Keyed by `base` (stable across reorders) rather than by the
        # displayed label, which may carry a plan number that shifts.
        lines.append(
            f"_level, _level_created = _upsert_level({repr(base)}, {repr(level_label)}, "
            f"{repr(el.name)}, storey={el.kind == 'plan'}, "
            f"plan_number={number!r}, plan_name={repr(title)})"
        )
        tiles = compute_image_tiles(img, warnings, tile=tile_big_png)
        tiles_literal = ", ".join(
            f"({t.name!r}, {t.label!r}, {t.filepath!r}, "
            f"{t.cx:.3f}, {t.cy:.3f}, {t.cz:.1f}, {t.xsize:.3f}, {t.ysize:.3f})"
            for t in tiles
        )
        lines.append(
            f"_img = _upsert_image_tiles({repr(img.name)}, {repr(img.label)}, "
            f"[{tiles_literal}])"
        )
        # Plans additionally get a north symbol at the project origin baked
        # into their Datum compound (plans keep real-world XY, so the origin
        # is at FreeCAD (0,0) on every plan) -- oriented by the title block's
        # Site north angle, pointing project +Y when it is unset.
        # Facades/sections get their section line baked into the same
        # compound instead (one reference object per Level, like plans);
        # sl.z always equals da.cz (both _Z_FLAT_MM), so only XY is passed.
        north_arg = f", north_deg={north_deg!r}" if el.kind == "plan" else ""
        sl_arg = (
            f", section_line=({sl.x1:.3f}, {sl.y1:.3f}, {sl.x2:.3f}, {sl.y2:.3f})"
            if sl is not None else ""
        )
        lines.append(
            f"_datum = _upsert_datum_pair({repr(base + 'Datum')}, {repr(el.name + ' Datum')}, "
            f"{da.cx:.3f}, {da.cy:.3f}, {db.cx:.3f}, {db.cy:.3f}, {da.cz:.1f}{north_arg}{sl_arg})"
        )
        lines.append(f"_assign_layer({_LAYER_VARS['Datum']}, _datum)")
        lines.append(f"_nest(_level, _img, _datum)")
        if sl is not None:
            # The section line used to be its own object -- clean it up from
            # documents built by older macro versions (same convention as the
            # PageImage/PrintFrame removals below).
            lines.append(f"_remove_obj({repr(sl.name)})")
        if el.kind == "plan":
            # LV95 origin annotation next to the north symbol (E / N /
            # altitude, one per line) -- belongs to the datum: created,
            # updated and removed together with it, filed in the same Level
            # on the Datum layer, lifted above the opaque plan image like
            # the symbol itself. Removed when no origin field is set any
            # more, so the annotation can never outlive its source data.
            origin_key = base + "OriginText"
            if origin_lines_txt:
                lines.append(
                    f"_origin_txt = _upsert_text({repr(origin_key)}, "
                    f"{repr(el.name + ' Origin')}, {origin_lines_txt!r}, "
                    f"{_ORIGIN_TEXT_X_MM:.3f}, {_ORIGIN_TEXT_Y_MM:.3f}, "
                    f"{_Z_FLAT_MM + _Z_LINE_LIFT_MM:.1f}, "
                    f"tag_h={_ANNOTATION_FONT_MM!r})"
                )
                lines.append(f"_assign_layer({_LAYER_VARS['Datum']}, _origin_txt)")
                lines.append("_nest(_level, _origin_txt)")
            else:
                lines.append(f"_remove_by_key({repr(origin_key)})")

        if page_template and include_layout:
            toprint_name = base + "ToPrint"
            page_name = base + "Page"
            # ":" is invalid/unwelcome in exported PDF filenames -- this
            # string is also the Page's Label (drives the suggested PDF
            # filename), so the scale's ":" becomes "-" here specifically.
            # The standalone "Scale" field below keeps the normal ":" form.
            plan_nr = f"{proj.project_code} {number} {el.name} {paper_size} {scale}".strip()
            plan_nr = plan_nr.replace(":", "-")
            editable_texts = {
                "ProjectName":    proj.project_title,
                "ProjectStreet":  proj.project_street,
                "ProjectTown":    proj.project_town,
                "OwnerLabel":     proj.owner_label,
                "OwnerName":      proj.owner_name,
                "OwnerAddress1":  proj.owner_address1,
                "OwnerAddress2":  proj.owner_address2,
                # Per-element only: blank here = blank on the page.
                "BuildingName":   building_by_name[el.kind].get(el.name, "") or "",
                "PlanName":       title,
                "PlanType":       proj.plan_type,
                "DrawnInfo":      f"Gezeichnet von {proj.drawn_by} {proj.drawn_date}".strip(),
                "Scale":          scale,
                "PlanNr":         plan_nr,
            }
            lines.append(
                f"_toprint = _upsert_group({repr(toprint_name)}, {repr(f'{number} to print')})"
            )
            lines.append("_nest(_level, _toprint)")
            if el.kind == "plan":
                lines.extend(_section_marker_lines(
                    el, layout.elements, "_toprint", include_by_name["section"]
                ))
            page_tpl = (template_variants or {}).get(
                "plan" if el.kind == "plan" else "other"
            ) or page_template
            lines.append(
                f"_page = _upsert_page({repr(page_name)}, {repr(plan_nr)}, "
                f"{repr(page_tpl)}, {editable_texts!r})"
            )
            lines.append("_nest(_layout, _page)")
            lines.append(
                f"_upsert_draft_view({repr(base + 'DraftView')}, _page, _toprint, "
                f"{1.0 / scale_denom!r}, {line_width!r})"
            )
            # Pages used to carry the rendered PNG as a background
            # DrawViewImage plus a grey Print Frame pinning the DraftView's
            # bbox (removed in v0.24.0) -- clean both up from documents built
            # by older macro versions.
            lines.append(f"_remove_obj({repr(base + 'PageImage')})")
            lines.append(f"_remove_obj({repr(base + 'PrintFrame')})")

        # File this Level under its type group.
        _parent_var = _FOLDERS[el.kind][2]
        lines.append(f"_nest({_parent_var}, _level)")
        lines.append("")

    # Clean up Datum objects left behind by a since-renamed/removed element
    # (see _prune_stale_datums's own docstring).
    # A sorted list (not a set) so its repr -- embedded literally below -- is
    # deterministic across runs; Python's set repr order depends on string
    # hash randomization and would otherwise make byte-identical
    # regeneration (and this module's golden-file tests) flaky.
    current_datum_keys = sorted({_ident(el.name) + "Datum" for el in layout.elements})
    lines.append("# ── Prune Datum objects for elements no longer in the project")
    lines.append(f"_prune_stale_datums({current_datum_keys!r})")
    lines.append("")

    # Global Z=0 reference line — filed under the Building (spans all sections).
    if layout.z0_line is not None:
        z0 = layout.z0_line
        lines.append("# ── Z0 Level: global Z=0 reference line (runs across the image band)")
        lines.append(
            f"_z0 = _upsert_line('Z0Line', 'Z0 Level', "
            f"{z0.x1:.3f}, {z0.y1:.3f}, {z0.x2:.3f}, {z0.y2:.3f}, "
            f"{z0.z:.1f})"
        )
        lines.append(f"_assign_layer({_LAYER_VARS['Datum']}, _z0)")
        lines.append("_nest(_building, _z0)")
        # Altitude annotation above the line's left end ("+/- 0.00 = <alt>
        # m ü. M.") -- belongs to the Z0 object: same layer, same Building
        # parent, removed when origin_elevation is unset. z0.z already
        # carries the image lift.
        if z0_text is not None:
            lines.append(
                f"_z0txt = _upsert_text('Z0Text', 'Z0 Altitude', {z0_text!r}, "
                f"{z0.x1:.3f}, {z0.y1 + _Z0_TEXT_LIFT_MM:.3f}, {z0.z:.1f}, "
                f"tag_h={_ANNOTATION_FONT_MM!r})"
            )
            lines.append(f"_assign_layer({_LAYER_VARS['Datum']}, _z0txt)")
            lines.append("_nest(_building, _z0txt)")
        else:
            lines.append("_remove_by_key('Z0Text')")
        lines.append("")

    # Layout group is filed last, so it sits at the bottom of Building's
    # children regardless of when its Pages were added to it above.
    if page_template:
        lines.append("_nest(_building, _layout)")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(layout.elements)))
    return "\n".join(lines)
